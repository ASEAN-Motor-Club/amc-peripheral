#!/usr/bin/env python3
"""Build the radio genre playlists from genre_map.json (+ the curated BattleSpec mix).

Run on the radio host (amc-peripheral):

    python3 build_genre_dirs.py

Each genre dir (/var/lib/radio/genre_<name>/) and the curated mix dir
(/var/lib/radio/genre_battlespec/) are symlink farms pointing into
/var/lib/radio/prev_requests.  Liquidsoap's `playlist("/var/lib/radio/<dir>")`
reads the directory and plays the symlinked files.  Symlinks (not copies) keep
the pool the single source of truth: removing a pool file removes it from the
blocks too.  The original "<Requester>-<Title>.<ext>" filename is kept so
the on-air title/requester parsing (`parse_song_info`) is unchanged, and the
dirs sit at the same depth as prev_requests for the same reason.

Idempotent: rebuilds each dir's link set from the map, deleting stale links.
Any genre label map entry without a GENRE_DIRS entry is ignored (the map holds
the full classification; only the genres wired into liquidsoap.nix get dirs).
The BattleSpec mix (battlespec_mix.json, tracks with >= 5 total requests) is
built the same way into genre_battlespec for the weekly Saturday block.
"""

from __future__ import annotations

import json
import os
import sys

RADIO = "/var/lib/radio"
POOL = os.path.join(RADIO, "prev_requests")
MAP_PATH = os.path.join(RADIO, "genre_map.json")
MIX_PATH = os.path.join(RADIO, "battlespec_mix.json")

# genre label (in genre_map.json) -> dir name referenced by liquidsoap.nix
GENRE_DIRS = {
    "Electronic/Dance": "genre_electronic",
    "Soundtrack/Game/Anime": "genre_ost",
    "Rock": "genre_rock",
    "K-Pop/J-Pop": "genre_kpop",
}

# curated mix: dir name referenced by liquidsoap.nix -> source json file
MIX_DIRS = {
    "genre_battlespec": "battlespec_mix.json",
}


def build_dir(dirname: str, want: set[str], pool: set[str]) -> int:
    """Point dirname's symlink farm at exactly `want` pool files. Returns link count."""
    path = os.path.join(RADIO, dirname)
    os.makedirs(path, exist_ok=True)
    want = want & pool

    # drop stale links (file removed from the pool, or no longer in this set)
    for existing in os.listdir(path):
        if existing not in want:
            target = os.path.join(path, existing)
            if os.path.islink(target) or os.path.isfile(target):
                os.unlink(target)

    for name in sorted(want):
        link = os.path.join(path, name)
        src = os.path.join(POOL, name)
        if os.path.islink(link):
            if os.readlink(link) == src:
                continue
            os.unlink(link)
        elif os.path.exists(link):
            os.unlink(link)
        os.symlink(src, link)

    print(f"{dirname:18s} {len(want):5d} links")
    return len(want)


def main() -> int:
    with open(MAP_PATH, encoding="utf-8") as fh:
        genre_map: dict[str, str] = json.load(fh)

    pool = set(os.listdir(POOL))
    total = 0
    for label, dirname in GENRE_DIRS.items():
        want = {name for name, genre in genre_map.items() if genre == label}
        total += build_dir(dirname, want, pool)

    for dirname, filename in MIX_DIRS.items():
        mix_file = os.path.join(RADIO, filename)
        if not os.path.exists(mix_file):
            print(f"{dirname:18s} skipped (no {filename})")
            continue
        with open(mix_file, encoding="utf-8") as fh:
            mix = json.load(fh)
        tracks = mix.get("tracks", mix)
        total += build_dir(dirname, set(tracks), pool)

    missing = [n for n in genre_map if n not in pool]
    print(f"map entries {len(genre_map)}, missing from pool {len(missing)}, links total {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
