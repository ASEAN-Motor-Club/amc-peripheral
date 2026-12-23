{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.services.amc-peripheral;
in {
  config = lib.mkIf cfg.enable {
    services.liquidsoap.streams = {
      radio = pkgs.writeText "radio.liq" ''
        log.level := 3
        settings.decoder.file_extensions.ffmpeg := ["opus", "webm", "ogg", "mp3", "mp4", "m4a", "wav", "flac", "aac"]
        enable_replaygain_metadata()
        default_playlist = amplify(0.005, noise())
        settings.encoder.metadata.export := ["filename", "artist", "title", "album", "genre", "date", "tracknumber", "comment", "track", "year", "dj", "next", "apic", "metadata_url", "metadata_block_picture", "coverart"]
        queue = request.queue(id="song_requests")
        segments = request.queue(id="segments")

        race_mode = interactive.bool("race_mode", false)
        event_mode = interactive.bool("event_mode", false)
        live = input.rtmp("rtmp://0.0.0.0:1936/live/abc123")
        announcements = request.queue(id="announcements")

        jingles = playlist(reload_mode="watch", "/var/lib/radio/jingles")
        talkshows = mksafe(
          playlist(
            reload=1,
            reload_mode="rounds",
            "/var/lib/radio/playlist/playlist.txt"
          )
        )
        def insert_intro(a, b)
          if b.metadata["intro"] != "" then
            sequence([
              a.source,
              (sequence(merge=true, [
                (once(single(b.metadata["intro"])):source),
                b.source
              ]):source)
            ])
          else
            sequence([a.source, b.source])
          end
        end

        # songs = playlist(reload_mode="watch", "/var/lib/radio/songs")
        songs = playlist("/var/lib/radio/prev_requests")

        # --- Evening genre blocks: 19:00-23:00 SEA (UTC+7) ---
        # The blocks only shape the BACKGROUND rotation. q_or_songs still
        # prefers the request queue, so a queued request always plays next
        # (the block resumes when the queue is empty).
        # The genre dirs are symlink farms built from /var/lib/radio/genre_map.json
        # by radio/build_genre_dirs.py — one dir per genre, same directory depth
        # as prev_requests so on-air title parsing (Requester-Title) still works.
        genre_electronic = playlist("/var/lib/radio/genre_electronic")
        genre_ost = playlist("/var/lib/radio/genre_ost")
        genre_rock = playlist("/var/lib/radio/genre_rock")
        genre_kpop = playlist("/var/lib/radio/genre_kpop")
        genre_battlespec = playlist("/var/lib/radio/genre_battlespec")
        christmas_songs = playlist("/var/lib/radio/christmas_songs")

        # The host clock is UTC; SEA local time (+07, no DST) is derived here
        # (time.predicate ignores its weekday part, so the day test is a lambda).
        def sea_clock() =
          t = time.utc()
          h = t.hour + 7
          d = t.week_day + (if h >= 24 then 1 else 0 end)
          wd = if d > 7 then d - 7 else d end
          hr = if h >= 24 then h - 24 else h end
          {week_day = wd, hour = hr}
        end

        # One-off Christmas Day event: 25 Dec SEA (24 Dec 17:00 UTC .. 25 Dec 17:00 UTC).
        def christmas_day() =
          def pred() =
            t = time.utc()
            (t.month == 12 and t.day == 24 and t.hour >= 17) or
              (t.month == 12 and t.day == 25 and t.hour < 17)
          end
          pred
        end

        def evening_block(days) =
          def pred() =
            c = sea_clock()
            c.hour >= 19 and c.hour < 23 and list.mem(c.week_day, days)
          end
          pred
        end

        # week_day: 1=Mon .. 7=Sun. Mon/Fri electronic, Tue OST, Wed/Sun rock,
        # Thu K-Pop/J-Pop, Sat BattleSpec Song Request Mix (19-23 SEA = 12-16 UTC);
        # the full pool plays the other hours.
        rotation = switch(track_sensitive=true, [
          (christmas_day(), christmas_songs),
          (evening_block([1, 5]), genre_electronic),
          (evening_block([2]), genre_ost),
          (evening_block([3, 7]), genre_rock),
          (evening_block([4]), genre_kpop),
          (evening_block([6]), genre_battlespec),
          ({true}, songs)
        ])

        # songs = random(weights=[1, 2], [songs, prev_requests])
        q_or_songs = amplify(1., override="replaygain_track_gain",
          fallback(track_sensitive=true, [queue, rotation]))

        event_songs = crossfade(amplify(1., override="replaygain_track_gain",
          playlist(reload_mode="watch", "/var/lib/radio/event_songs")))

        event_jingles = playlist("/var/lib/radio/event_jingles")
        event_jingles = delay(180., event_jingles)

        race_songs = crossfade(amplify(1., override="replaygain_track_gain",
          playlist(reload_mode="watch", "/var/lib/radio/race_songs")))
        current_source_type = ref("music")
        talkshows_or_jingles = rotate(weights=[1, 2], [talkshows, jingles])
        segments_or_talking = fallback(track_sensitive=true, [segments, talkshows_or_jingles])
        segments_or_talking.on_track(fun (_) -> current_source_type := "talking")
        q_or_songs.on_track(fun (_) -> current_source_type := "music")
        prog = rotate(weights=[1,1,3], [
          segments_or_talking,
          blank(duration=2.0),
          q_or_songs,
        ])
        prog = cross(insert_intro, prog)

        radio_unnormaliszed = fallback(
          track_sensitive=false,
          [prog, default_playlist]
        )

        live = blank.strip(max_blank=2., min_noise=.1, threshold=-20., live)

        radio = amplify(2., radio_unnormaliszed)

        radio = switch(
          track_sensitive=false,
          [
            (race_mode, smooth_add(duration=0.5, special=live, normal=smooth_add(duration=0.5, special=announcements, normal=race_songs))),
            (event_mode, radio_unnormaliszed),
            ({true}, smooth_add(duration=0.5, special=announcements, normal=radio))
          ]
        )

        radio = fallback(
          track_sensitive=false,
          [radio, default_playlist]
        )

        # --- Harbor HTTP API (port 6001) ---

        last_metadata = ref([])
        q_or_songs.on_track(fun (m) -> last_metadata := m)
        def show_metadata(_)
          http.response(
            content_type="application/json; charset=UTF-8",
            data=metadata.json.stringify(last_metadata())
          )
        end
        harbor.http.register.simple(port=6001, "/metadata", show_metadata)

        def handle_push(req)
          uri = req.query["uri"]
          if uri == "" then
            http.response(status_code=400, content_type="application/json", data='{"error":"missing uri param"}')
          else
            rid = request.create(uri)
            # Resolve BEFORE queueing: resolution parses the annotate:
            # metadata, checks the file exists and is decodable, and
            # returns false on any of those failures. This makes push
            # failures synchronous — previously a broken URI was accepted
            # with {"ok":true} and only died minutes later with a silent
            # [request.dynamic] "Fetch failed" in the journal (the
            # double-encoded URIs of push #97 killed EVERY request this
            # way for ~19h before anyone could see it).
            resolved = request.resolve(rid, timeout=10.)
            if not resolved then
              tr = request.log(rid)
              print("PUSH-REJECTED rid=#{rid} uri=#{uri} trace=#{tr}")
              http.response(status_code=502, content_type="application/json", data='{"ok":false,"id":"#{rid}","error":"resolve failed","trace":"#{tr}"}')
            else
              queue.push(rid)
              http.response(content_type="application/json", data='{"ok":true,"id":"#{rid}"}')
            end
          end
        end
        harbor.http.register.simple(port=6001, method="POST", "/push", handle_push)

        def handle_queue_length(_)
          n = list.length(queue.queue())
          http.response(content_type="application/json", data='{"length":#{n}}')
        end
        harbor.http.register.simple(port=6001, "/queue_length", handle_queue_length)

        def handle_skip(_)
          source.skip(q_or_songs)
          http.response(content_type="application/json", data='{"ok":true}')
        end
        harbor.http.register.simple(port=6001, method="POST", "/skip", handle_skip)

        def handle_push_announcement(req)
          uri = req.query["uri"]
          if uri == "" then
            http.response(status_code=400, content_type="application/json", data='{"error":"missing uri param"}')
          else
            announcements.push(request.create(uri))
            http.response(content_type="application/json", data='{"ok":true}')
          end
        end
        harbor.http.register.simple(port=6001, method="POST", "/push_announcement", handle_push_announcement)

        def handle_push_segment(req)
          uri = req.query["uri"]
          if uri == "" then
            http.response(status_code=400, content_type="application/json", data='{"error":"missing uri param"}')
          else
            segments.push(request.create(uri))
            http.response(content_type="application/json", data='{"ok":true}')
          end
        end
        harbor.http.register.simple(port=6001, method="POST", "/push_segment", handle_push_segment)

        def handle_current_source(_)
          http.response(
            content_type="application/json",
            data='{"source_type":"#{current_source_type()}"}'
          )
        end
        harbor.http.register.simple(port=6001, "/current_source", handle_current_source)

        def handle_set_var(req)
          name = req.query["name"]
          value = req.query["value"]
          if name == "event_mode" then
            event_mode.set(value == "true")
            http.response(content_type="application/json", data='{"ok":true}')
          elsif name == "race_mode" then
            race_mode.set(value == "true")
            http.response(content_type="application/json", data='{"ok":true}')
          else
            http.response(status_code=400, content_type="application/json", data='{"error":"unknown var"}')
          end
        end
        harbor.http.register.simple(port=6001, method="POST", "/set_var", handle_set_var)

        radio = source.drop.metadata(radio)


        output.icecast(
          %mp3(bitrate=128),
          radio,
          host = "localhost",
          port = 8000,
          password = "hackme",
          mount = "/stream"
        )

        # Alternate Ogg Opus output (better audio quality per bitrate for modern
        # HTML5 players that support Opus natively).
        output.icecast(
          %ogg(%opus(bitrate=80, vbr="constrained", application="audio")),
          radio,
          host = "localhost",
          port = 8000,
          password = "hackme",
          mount = "/stream.opus"
        )

      '';
      fallback = pkgs.writeText "fallback.liq" ''
        output.icecast(
          %mp3(bitrate=128),
          mksafe(playlist(reload_mode="watch", "/var/lib/radio/prev_requests")),
          host = "localhost",
          port = 8000,
          password = "hackme",
          mount = "/fallback"
        )
      '';
    };
  };
}
