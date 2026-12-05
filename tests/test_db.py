import pytest
from amc_peripheral.db import RadioDB

@pytest.fixture
def db(tmp_path):
    # Use a real file in tmp_path for testing or :memory:
    # sqlite-utils works fine with :memory:
    db_path = tmp_path / "test_radio.db"
    return RadioDB(str(db_path))

def test_add_request(db):
    pk = db.add_request(
        discord_id="123456",
        song_title="Test Song",
        song_url="https://youtube.com/v=test",
        requester_name="TestUser"
    )
    assert pk is not None
    
    requests = db.get_requests_by_user("123456")
    assert len(requests) == 1
    assert requests[0]["song_title"] == "Test Song"
    assert requests[0]["requester_name"] == "TestUser"

def test_top_requested(db):
    db.add_request("1", "Song A", "url_a", "User 1")
    db.add_request("2", "Song A", "url_a", "User 2")
    db.add_request("3", "Song B", "url_b", "User 3")
    
    top = db.get_top_requested_songs(limit=5)
    assert len(top) == 2
    assert top[0]["song_title"] == "Song A"
    assert top[0]["request_count"] == 2
    assert top[1]["song_title"] == "Song B"
    assert top[1]["request_count"] == 1

def test_likes(db):
    # Add like
    db.add_like("123", "Cool Song", "url_cool")
    likes = db.get_likes_by_user("123")
    assert len(likes) == 1
    assert likes[0]["song_title"] == "Cool Song"
    assert likes[0]["is_liked"] == 1
    
    # Duplicate like should be updated (is_liked=1)
    db.add_like("123", "Cool Song", "url_cool")
    likes = db.get_likes_by_user("123")
    assert len(likes) == 1
    
    # Top liked
    db.add_like("456", "Cool Song", "url_cool")
    db.add_like("123", "Other Song", "url_other")
    
    top = db.get_top_liked_songs()
    assert top[0]["song_title"] == "Cool Song"
    assert top[0]["like_count"] == 2
    
    # Dislike a song
    success = db.add_dislike("123", "Cool Song")
    assert success is True
    likes = db.get_likes_by_user("123")
    assert len(likes) == 2 # "Cool Song" now has is_liked=0
    
    # Verify Stats
    stats = db.get_all_song_stats()
    # Cool song has 1 like (456) and 1 dislike (123)
    cool_stat = next(s for s in stats if s["song_title"] == "Cool Song")
    assert cool_stat["like_count"] == 1
    assert cool_stat["dislike_count"] == 1
    
    # Other song has 1 like
    other_stat = next(s for s in stats if s["song_title"] == "Other Song")
    assert other_stat["like_count"] == 1
    assert other_stat["dislike_count"] == 0

def test_add_dislike_new_song(db):
    # Testing disliking a song that was never liked
    success = db.add_dislike("999", "Bad Song")
    assert success is True
    stats = db.get_all_song_stats()
    bad_stat = next(s for s in stats if s["song_title"] == "Bad Song")
    assert bad_stat["like_count"] == 0
    assert bad_stat["dislike_count"] == 1


def test_add_auto_queue(db):
    """Test recording an auto-queued song."""
    pk = db.add_auto_queue("Artist A - Song A")
    assert pk is not None

    recent = db.get_recent_auto_queued(hours=1)
    assert len(recent) == 1
    assert recent[0]["song_title"] == "Artist A - Song A"


def test_get_recent_auto_queued_filtering(db):
    """Test that get_recent_auto_queued respects the time window."""
    db.add_auto_queue("Recent Song")

    # Should appear in a 1-hour window
    recent = db.get_recent_auto_queued(hours=1)
    assert len(recent) == 1

    # Should also appear in a 24-hour window
    recent_24 = db.get_recent_auto_queued(hours=24)
    assert len(recent_24) == 1

    # Add another
    db.add_auto_queue("Another Song")
    recent = db.get_recent_auto_queued(hours=1)
    assert len(recent) == 2


def test_add_and_get_news(db):
    """Test recording and retrieving generated news segments."""
    pk = db.add_news("Breaking news: Gangjung traffic jam reaches record levels!", "news_20260317.mp3")
    assert pk is not None

    news = db.get_recent_news(limit=5)
    assert len(news) == 1
    assert "Gangjung traffic jam" in news[0]["content"]
    assert news[0]["audio_filename"] == "news_20260317.mp3"

    # Add another and verify ordering (most recent first)
    db.add_news("Second news segment about racing.", "news2.mp3")
    news = db.get_recent_news(limit=5)
    assert len(news) == 2
    assert "Second news" in news[0]["content"]


def test_add_and_get_jingles(db):
    """Test recording and retrieving generated jingles."""
    pk = db.add_jingle("You're listening to Radio ASEAN, where the roads are long and the songs are longer!", "jingle0.mp3")
    assert pk is not None

    jingles = db.get_recent_jingles(limit=10)
    assert len(jingles) == 1
    assert "Radio ASEAN" in jingles[0]["script"]
    assert jingles[0]["audio_filename"] == "jingle0.mp3"

    # Add more and test limit
    for i in range(5):
        db.add_jingle(f"Jingle number {i}", f"jingle{i+1}.mp3")

    jingles = db.get_recent_jingles(limit=3)
    assert len(jingles) == 3


def test_add_news_no_audio(db):
    """Test adding news without audio filename."""
    pk = db.add_news("Text-only news segment")
    assert pk is not None

    news = db.get_recent_news(limit=1)
    assert news[0]["audio_filename"] is None
    assert "Text-only" in news[0]["content"]


def test_record_play_and_top_played(db):
    """Airplay log: counts per title, most-played first, newest wins ties."""
    assert db.record_play("Song A") is not None
    assert db.record_play("Song B") is not None
    assert db.record_play("Song C") is not None

    top = db.get_top_played_songs(limit=10)
    assert [row["song_title"] for row in top] == ["Song A", "Song B", "Song C"]
    assert all(row["play_count"] == 1 for row in top)

    # An empty/whitespace title is ignored rather than logged.
    assert db.record_play("   ") is None

    # limit is honoured
    assert len(db.get_top_played_songs(limit=2)) == 2


def test_record_play_dedupes_recent_same_title(db):
    """The 10s metadata poll must not log the same airing repeatedly."""
    assert db.record_play("Song A") is not None
    assert db.record_play("Song A") is None  # inside the dedupe window

    # A play older than the window is a genuine re-airing.
    db.db.conn.execute("UPDATE song_plays SET played_at = '2020-01-01T00:00:00+00:00'")
    db.db.conn.commit()
    assert db.record_play("Song A") is not None
    assert db.get_top_played_songs(limit=1)[0]["play_count"] == 2


def test_top_requested_since_window(db):
    """The requested leaderboard supports an optional time window."""
    from datetime import datetime, timedelta, timezone

    db.add_request("1", "Old Song", "url_old", "User 1")
    db.add_request("2", "New Song", "url_new", "User 2")
    db.db.conn.execute(
        "UPDATE song_requests SET requested_at = ? WHERE song_title = 'Old Song'",
        [(datetime.now(timezone.utc) - timedelta(days=30)).isoformat()],
    )
    db.db.conn.commit()

    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    windowed = db.get_top_requested_songs(limit=10, since=since)
    assert [row["song_title"] for row in windowed] == ["New Song"]
    assert len(db.get_top_requested_songs(limit=10)) == 2


def test_top_requested_excludes_auto_queue(db):
    """DJ Annie's auto-queued rows are not member requests."""
    db.add_request(None, "Annie Pick", "url_a", "DJ Annie")
    db.add_request(None, "Annie Pick", "url_a", "DJ Annie")
    db.add_request("9", "Member Pick", "url_m", "RealUser")

    excluded = db.get_top_requested_songs(10, exclude_requester="DJ Annie")
    assert [row["song_title"] for row in excluded] == ["Member Pick"]
    assert excluded[0]["request_count"] == 1

    # Without the exclusion her auto-queue dominates.
    assert db.get_top_requested_songs(10)[0]["song_title"] == "Annie Pick"


def test_get_top_played_songs_window(db):
    """The panel is 7-day; older airings must drop out of the windowed query."""
    from datetime import datetime, timedelta, timezone

    db.record_play("Old Song")
    db.record_play("Fresh Song")
    db.db.conn.execute(
        "UPDATE song_plays SET played_at = ? WHERE song_title = 'Old Song'",
        [(datetime.now(timezone.utc) - timedelta(days=30)).isoformat()],
    )
    db.db.conn.commit()

    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    windowed = db.get_top_played_songs(10, since=since)
    assert [row["song_title"] for row in windowed] == ["Fresh Song"]

    # No window = all-time, both present.
    assert len(db.get_top_played_songs(10)) == 2


def test_backfill_song_plays_is_one_shot(db):
    """Historical requests seed the play log once, then the call is a no-op."""
    db.add_request("1", "Song A", "url_a", "User 1")
    db.add_request("2", "Song A", "url_a", "User 2")
    db.add_request("3", "Song B", "url_b", "User 3")

    assert db.backfill_song_plays() == 3
    top = db.get_top_played_songs(limit=2)
    assert top[0]["song_title"] == "Song A"
    assert top[0]["play_count"] == 2

    # Second call must not double the history.
    assert db.backfill_song_plays() == 0
    assert db.get_top_played_songs(limit=1)[0]["play_count"] == 2

    # Live plays keep accumulating on top of the seeded history (the seeded
    # row's timestamp is inside the dedupe window, so age it first).
    db.db.conn.execute("UPDATE song_plays SET played_at = '2020-01-01T00:00:00+00:00'")
    db.db.conn.commit()
    db.record_play("Song B")
    assert db.get_top_played_songs(limit=2)[1]["play_count"] == 2


def test_get_recent_plays_newest_first_and_excludes_current(db):
    for title in ("First", "Second", "Third"):
        db.record_play(title)

    recent = db.get_recent_plays(10, exclude_title="Third")
    assert [r["song_title"] for r in recent] == ["Second", "First"]
    # Every row carries its airtime so the panel can say how long ago it was.
    assert all(r["played_at"] for r in recent)

    # Without an exclusion the on-air track leads the list.
    assert db.get_recent_plays(10)[0]["song_title"] == "Third"


def test_get_recent_plays_collapses_adjacent_repeats(db):
    from datetime import datetime, timezone, timedelta

    base = datetime.now(timezone.utc)
    for i, title in enumerate(["Loop", "Loop", "Other", "Loop"]):
        db.db["song_plays"].insert({
            "song_title": title,
            "played_at": (base + timedelta(seconds=i)).isoformat(),
        })

    titles = [r["song_title"] for r in db.get_recent_plays(10)]
    assert titles == ["Loop", "Other", "Loop"]


def test_get_recent_plays_skips_unparsed_filenames(db):
    """Cache tracks whose metadata never parsed must not render as titles."""
    for i, title in enumerate(["Real Song", "https:__youtu.be_abc123"]):
        db.db["song_plays"].insert({
            "song_title": title,
            "played_at": f"2026-01-02T00:0{i}:00+00:00",
        })

    titles = [r["song_title"] for r in db.get_recent_plays(10)]
    assert titles == ["Real Song"]


def test_get_recent_plays_respects_limit(db):
    for i in range(12):
        db.db["song_plays"].insert({
            "song_title": f"Track {i}",
            "played_at": f"2026-01-01T00:{i:02d}:00+00:00",
        })

    recent = db.get_recent_plays(5)
    assert len(recent) == 5
    assert recent[0]["song_title"] == "Track 11"
    assert recent[-1]["song_title"] == "Track 7"


def test_get_requester_habits_aggregation(db):
    """Habit query aggregates counts by requester (case-insensitive) and top titles."""
    from datetime import datetime, timezone, timedelta

    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
    rows = [
        # Alice: 3 in 14d (2 within 7d), 1 older (20d ago), mixed casing
        ("Alice", "Artist A - Hit One", "url1", now - timedelta(hours=2)),
        ("alice", "Artist A - Hit One", "url1", now - timedelta(days=2)),
        ("ALICE", "Artist B - Track Two", "url2", now - timedelta(days=10)),
        ("Alice", "Artist C - Old Track", "url3", now - timedelta(days=20)),
        # Older than 30d: excluded
        ("Alice", "Ancient Track", "url4", now - timedelta(days=40)),
        # Bob: 1 request
        ("Bob", "Artist D - Solo", "url5", now - timedelta(days=1)),
        # Automated DJ Annie: excluded
        ("DJ Annie", "Trending Hit", "url6", now - timedelta(hours=1)),
    ]
    for name, title, url, ts in rows:
        db.db["song_requests"].insert({
            "discord_id": None,
            "song_title": title,
            "song_url": url,
            "requester_name": name,
            "requested_at": ts.isoformat(),
        })

    habits = db.get_requester_habits(days=30, window_days=14, now=now)
    names = [h["requester_name"].lower() for h in habits]
    assert "dj annie" not in names
    assert names == ["alice", "bob"]

    alice = habits[0]
    assert alice["request_count"] == 4
    assert alice["count_window"] == 3
    assert alice["count_7d"] == 2
    assert alice["last_requested_at"] == (now - timedelta(hours=2)).isoformat()
    assert alice["top_titles"][0]["song_title"] == "Artist A - Hit One"
    assert alice["top_titles"][0]["count"] == 2


def test_get_recent_played_titles(db):
    """Recent played/requested titles respect the hour window."""
    from datetime import datetime, timezone, timedelta

    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
    db.db["song_requests"].insert({
        "discord_id": None,
        "song_title": "Fresh Request",
        "song_url": "u1",
        "requester_name": "Alice",
        "requested_at": (now - timedelta(hours=2)).isoformat(),
    })
    db.db["song_requests"].insert({
        "discord_id": None,
        "song_title": "Stale Request",
        "song_url": "u2",
        "requester_name": "Alice",
        "requested_at": (now - timedelta(hours=8)).isoformat(),
    })
    db.db["song_plays"].insert({
        "song_title": "Fresh Play",
        "played_at": (now - timedelta(hours=1)).isoformat(),
    })

    recent = set(db.get_recent_played_titles(hours=6, now=now))
    assert "Fresh Request" in recent
    assert "Fresh Play" in recent
    assert "Stale Request" not in recent


def test_pending_offers_lifecycle_and_rate_limits(db):
    """Pending offers persist, expire, update status cleanly, and enforce counts."""
    from datetime import datetime, timezone, timedelta

    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
    offer_id = db.add_pending_offer(
        "DriverOne",
        ["Artist A - Song 1", "Artist B - Song 2"],
        ttl_minutes=10,
        now=now,
    )
    assert offer_id is not None

    # Active and case-insensitive lookup
    fetched = db.get_pending_offer("driverone", now=now + timedelta(minutes=5))
    assert fetched is not None
    assert fetched["id"] == offer_id
    assert fetched["songs"] == ["Artist A - Song 1", "Artist B - Song 2"]
    assert fetched["status"] == "pending"

    # Expired after TTL
    assert db.get_pending_offer("DriverOne", now=now + timedelta(minutes=11)) is None

    # Rate limit queries
    assert db.count_offers_since(hours=1, now=now + timedelta(minutes=5)) == 1
    assert db.count_offers_since(hours=1, now=now + timedelta(hours=2)) == 0
    assert db.has_recent_offer_for_player("driverone", hours=24, now=now + timedelta(hours=12)) is True
    assert db.has_recent_offer_for_player("driverone", hours=24, now=now + timedelta(hours=25)) is False
    assert db.has_recent_offer_for_player("OtherPlayer", hours=24, now=now + timedelta(minutes=5)) is False

    # Status update commits inside transaction and hides offer from pending lookup
    assert db.set_offer_status(offer_id, "accepted") is True
    assert db.db.conn.in_transaction is False
    assert db.get_pending_offer("DriverOne", now=now + timedelta(minutes=5)) is None
