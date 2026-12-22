#!/usr/bin/env python3
"""Build the radio genre playlists from genre_map.json.

Run on the radio host (amc-peripheral):

    python3 build_genre_dirs.py

Each genre dir (/var/lib/radio/genre_<name>/) is a symlink farm pointing into
/var/lib/radio/prev_requests.  Liquidsoap's `playlist("/var/lib/radio/genre_<name>")`
reads the directory and plays the symlinked files.  Symlinks (not copies) keep
the pool the single source of truth: removing a pool file removes it from the
genre blocks too.  The original "<Requester>-<Title>.<ext>" filename is kept so
the on-air title/requester parsing (`parse_song_info`) is unchanged, and the
dirs sit at the same depth as prev_requests for the same reason.

Idempotent: rebuilds each dir's link set from the map, deleting stale links.
Any genre label map entry without a GENRE_DIRS entry is ignored (the map holds
the full classification; only the genres wired into liquidsoap.nix get dirs).
"""

from __future__ import annotations

import json
import os
import sys

RADIO = "/var/lib/radio"
POOL = os.path.join(RADIO, "prev_requests")
MAP_PATH = os.path.join(RADIO, "genre_map.json")

# genre label (in genre_map.json) -> dir name referenced by liquidsoap.nix
GENRE_DIRS = {
    "Electronic/Dance": "genre_electronic",
    "Soundtrack/Game/Anime": "genre_ost",
    "Rock": "genre_rock",
    "K-Pop/J-Pop": "genre_kpop",
}


def main() -> int:
    with open(MAP_PATH, encoding="utf-8") as fh:
        genre_map: dict[str, str] = json.load(fh)

    pool = set(os.listdir(POOL))
    total = 0
    for label, dirname in GENRE_DIRS.items():
        path = os.path.join(RADIO, dirname)
        os.makedirs(path, exist_ok=True)
        want = {name for name, genre in genre_map.items() if genre == label and name in pool}

        # drop stale links (file removed from the pool, or no longer in this genre)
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
        total += len(want)

    missing = [n for n in genre_map if n not in pool]
    print(f"map entries {len(genre_map)}, missing from pool {len(missing)}, links total {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
