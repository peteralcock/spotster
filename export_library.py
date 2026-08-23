#!/usr/bin/env python3
"""Export a user's Spotify Liked Songs and playlists to a CSV file.

Requires a Spotify API app (https://developer.spotify.com/dashboard) with
SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET / SPOTIPY_REDIRECT_URI set (see
.env.example). Run `download.py` afterwards to fetch the audio with spotdl.
"""
import argparse
import csv
import os
import sys

import spotipy
from spotipy.oauth2 import SpotifyOAuth

SCOPE = "user-library-read playlist-read-private playlist-read-collaborative"
CSV_FIELDS = [
    "source", "track_name", "artists", "album",
    "spotify_id", "spotify_url", "duration_ms", "added_at",
]


def get_client() -> spotipy.Spotify:
    missing = [
        var for var in ("SPOTIPY_CLIENT_ID", "SPOTIPY_CLIENT_SECRET", "SPOTIPY_REDIRECT_URI")
        if not os.environ.get(var)
    ]
    if missing:
        sys.exit(
            f"Missing environment variable(s): {', '.join(missing)}. "
            "Copy .env.example to .env, fill in your Spotify app credentials, "
            "and export them into your shell before running this script."
        )
    return spotipy.Spotify(auth_manager=SpotifyOAuth(scope=SCOPE, open_browser=False))


def track_row(source: str, item: dict, added_at: str = "") -> dict | None:
    track = item.get("track") if "track" in item else item
    if not track or not track.get("id"):
        return None  # skip local files / removed tracks
    return {
        "source": source,
        "track_name": track["name"],
        "artists": "; ".join(a["name"] for a in track["artists"]),
        "album": track["album"]["name"],
        "spotify_id": track["id"],
        "spotify_url": track["external_urls"]["spotify"],
        "duration_ms": track["duration_ms"],
        "added_at": added_at,
    }


def fetch_liked_songs(sp: spotipy.Spotify) -> list[dict]:
    rows, offset = [], 0
    while True:
        page = sp.current_user_saved_tracks(limit=50, offset=offset)
        if not page["items"]:
            break
        for item in page["items"]:
            row = track_row("Liked Songs", item["track"], item.get("added_at", ""))
            if row:
                rows.append(row)
        offset += len(page["items"])
        if not page.get("next"):
            break
    return rows


def fetch_playlist_tracks(sp: spotipy.Spotify, playlist_id: str, playlist_name: str) -> list[dict]:
    rows, offset = [], 0
    while True:
        page = sp.playlist_items(
            playlist_id,
            additional_types=["track"],
            limit=100,
            offset=offset,
        )
        if not page["items"]:
            break
        for item in page["items"]:
            row = track_row(playlist_name, item, item.get("added_at", ""))
            if row:
                rows.append(row)
        offset += len(page["items"])
        if not page.get("next"):
            break
    return rows


def fetch_playlists(sp: spotipy.Spotify) -> list[dict]:
    rows, offset = [], 0
    while True:
        page = sp.current_user_playlists(limit=50, offset=offset)
        if not page["items"]:
            break
        for playlist in page["items"]:
            print(f"  fetching playlist: {playlist['name']}", file=sys.stderr)
            rows.extend(fetch_playlist_tracks(sp, playlist["id"], playlist["name"]))
        offset += len(page["items"])
        if not page.get("next"):
            break
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", default="spotify_library.csv", help="CSV output path")
    parser.add_argument("--liked-only", action="store_true", help="Skip playlists, export Liked Songs only")
    args = parser.parse_args()

    sp = get_client()

    print("Fetching Liked Songs...", file=sys.stderr)
    rows = fetch_liked_songs(sp)

    if not args.liked_only:
        print("Fetching playlists...", file=sys.stderr)
        rows.extend(fetch_playlists(sp))

    with open(args.output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} rows to {args.output}", file=sys.stderr)


if __name__ == "__main__":
    main()
