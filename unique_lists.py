#!/usr/bin/env python3
"""Turn a library CSV (from export_library.py or spotify_to_csv.py) into two
de-duplicated lists: songs.csv and artists.csv.

A song is counted once however many playlists it's in, and also when the same
recording appears on several releases (album, compilation, deluxe edition...)
with different Spotify IDs: songs are matched on title + artists, ignoring
case, extra spaces and artist order. Different titles stay different songs,
so "Song" and "Song - Remastered 2011" are listed separately.

Artists are taken from the semicolon-separated artists column, so names that
contain commas ("Earth, Wind & Fire") stay whole. Podcast episodes found in
playlists are kept out of both lists and written to episodes.csv instead.

Usage:
  python3 unique_lists.py spotify_library.csv            # writes songs.csv, artists.csv
  python3 unique_lists.py spotify_library.csv -o lists/  # into another folder
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from collections import defaultdict

LIKED = "Liked Songs"


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def split_artists(field: str) -> list[str]:
    names, seen = [], set()
    for name in (field or "").split(";"):
        name = name.strip()
        if name and norm(name) not in seen:  # Spotify sometimes credits someone twice
            seen.add(norm(name))
            names.append(name)
    return names


def mmss(ms: str) -> str:
    if ":" in (ms or ""):
        return ms  # already m:ss (spotify_to_csv.py)
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        return ""
    return f"{ms // 60000}:{ms // 1000 % 60:02d}"


def read_rows(path: str):
    """Yield (source, title, artists, album, duration, added_at, url) per track row,
    for either exporter's column names."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            title = r.get("track_name", r.get("track", ""))
            if not title:
                continue  # note-only rows (unreadable playlist, empty playlist, ...)
            source = r.get("source") or r.get("collection") or ""
            if r.get("type") == "liked_song":
                source = LIKED
            duration = r.get("duration_ms") or r.get("duration") or ""
            yield (source, title.strip(), split_artists(r.get("artists", "")), r.get("album", ""),
                   duration, r.get("added_at", ""), r.get("spotify_url", ""))


def build(path: str):
    songs = {}  # key -> info
    for source, title, artists, album, duration, added, url in read_rows(path):
        key = (norm(title), tuple(sorted(norm(a) for a in artists)))
        # The copy whose details we show: the Liked Songs one, else the earliest added.
        rank = (source != LIKED, added or "~")
        song = songs.get(key)
        if song is None:
            song = songs[key] = {"sources": set(), "first_added": added, "rank": rank}
            song.update(title=title, artists=artists, album=album, duration=duration, url=url)
        elif rank < song["rank"]:
            song.update(title=title, artists=artists, album=album, duration=duration, url=url,
                        rank=rank)
        if added and (not song["first_added"] or added < song["first_added"]):
            song["first_added"] = added
        song["sources"].add(source)
    return list(songs.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv", help="Library CSV from export_library.py or spotify_to_csv.py")
    parser.add_argument("-o", "--output-dir", default=".", help="Folder for songs.csv and artists.csv")
    args = parser.parse_args()

    everything = build(args.csv)
    episodes = [s for s in everything if "/episode/" in (s["url"] or "")]
    songs = [s for s in everything if "/episode/" not in (s["url"] or "")]
    if not songs:
        sys.exit(f"No songs found in {args.csv}")
    songs.sort(key=lambda s: (norm("; ".join(s["artists"])), norm(s["title"])))

    artists = defaultdict(lambda: {"name": "", "songs": 0, "liked": 0, "sources": set()})
    for s in songs:
        for name in s["artists"]:
            a = artists[norm(name)]
            a["name"] = a["name"] or name
            a["songs"] += 1
            a["liked"] += LIKED in s["sources"]
            a["sources"] |= s["sources"] - {LIKED}

    os.makedirs(args.output_dir, exist_ok=True)
    songs_path = os.path.join(args.output_dir, "songs.csv")
    artists_path = os.path.join(args.output_dir, "artists.csv")

    with open(songs_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["title", "artists", "album", "duration", "liked", "playlist_count",
                    "playlists", "first_added", "spotify_url"])
        for s in songs:
            playlists = sorted(s["sources"] - {LIKED}, key=norm)
            w.writerow([s["title"], "; ".join(s["artists"]), s["album"], mmss(s["duration"]),
                        "yes" if LIKED in s["sources"] else "", len(playlists),
                        "; ".join(playlists), s["first_added"], s["url"]])

    ranked = sorted(artists.values(), key=lambda a: (-a["songs"], norm(a["name"])))
    with open(artists_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["artist", "songs", "liked_songs", "playlist_count"])
        for a in ranked:
            w.writerow([a["name"], a["songs"], a["liked"], len(a["sources"])])

    if episodes:
        episodes_path = os.path.join(args.output_dir, "episodes.csv")
        with open(episodes_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["title", "show", "duration", "playlists", "spotify_url"])
            for e in sorted(episodes, key=lambda e: (norm(e["album"]), norm(e["title"]))):
                w.writerow([e["title"], e["album"], mmss(e["duration"]),
                            "; ".join(sorted(e["sources"] - {LIKED}, key=norm)), e["url"]])
        print(f"{len(episodes)} podcast episodes (kept out of the lists) -> {episodes_path}",
              file=sys.stderr)
    print(f"{len(songs)} unique songs -> {songs_path}", file=sys.stderr)
    print(f"{len(ranked)} unique artists -> {artists_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
