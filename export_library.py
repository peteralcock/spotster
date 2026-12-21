#!/usr/bin/env python3
"""Export a user's Spotify Liked Songs and playlists to a CSV file.

Requires a Spotify API app (https://developer.spotify.com/dashboard) with
SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET / SPOTIPY_REDIRECT_URI set (see
.env.example). Run `download.py` afterwards to fetch the audio with spotdl.

Requests are paced and Spotify rate limits (HTTP 429) are waited out
visibly; see spotify_to_csv.py for the details.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth

from spotify_to_csv import (MAX_WAIT_SECONDS, PatientSpotify, RateLimited, every_page,
                            patient_session, quiet_spotipy_logs)

SCOPE = "user-library-read playlist-read-private playlist-read-collaborative"
CSV_FIELDS = [
    "source", "track_name", "artists", "album",
    "spotify_id", "spotify_url", "duration_ms", "added_at",
]


def get_client(max_wait: int) -> spotipy.Spotify:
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
    quiet_spotipy_logs()
    auth = SpotifyOAuth(scope=SCOPE, open_browser=False,
                        requests_session=patient_session(max_wait), requests_timeout=30)
    sp = PatientSpotify(auth_manager=auth, max_wait=max_wait)
    sp.current_user()  # log in before the output file is touched
    return sp


def track_row(source: str, track: dict | None, added_at: str = "") -> dict | None:
    if not track or not track.get("id"):
        return None  # skip local files / removed tracks / empty slots
    return {
        "source": source,
        "track_name": track.get("name") or "",
        "artists": "; ".join((a or {}).get("name") or "" for a in track.get("artists") or []),
        "album": (track.get("album") or {}).get("name") or "",
        "spotify_id": track["id"],
        "spotify_url": (track.get("external_urls") or {}).get("spotify")
        or f"https://open.spotify.com/track/{track['id']}",
        "duration_ms": track.get("duration_ms") or "",
        "added_at": added_at or "",
    }


def entry_track(entry: dict | None) -> dict | None:
    # Spotify renamed playlist entries' "track" key to "item" in 2026; accept both.
    entry = entry or {}
    return entry.get("item") or entry.get("track")


def fetch_liked_songs(sp: spotipy.Spotify) -> list[dict]:
    rows = []
    for saved in every_page(sp, sp.current_user_saved_tracks(limit=50)):
        row = track_row("Liked Songs", entry_track(saved), (saved or {}).get("added_at"))
        if row:
            rows.append(row)
    return rows


def fetch_playlist_tracks(sp: spotipy.Spotify, playlist_id: str, playlist_name: str) -> list[dict]:
    rows = []
    page = sp.playlist_items(playlist_id, additional_types=("track",), limit=50)
    for entry in every_page(sp, page):
        row = track_row(playlist_name, entry_track(entry), (entry or {}).get("added_at"))
        if row:
            rows.append(row)
    return rows


def fetch_playlists(sp: spotipy.Spotify) -> tuple[list[dict], list[str]]:
    rows, skipped = [], []
    for playlist in every_page(sp, sp.current_user_playlists(limit=50)):
        if not playlist:
            continue
        name = playlist.get("name") or playlist["id"]
        print(f"  fetching playlist: {name}", file=sys.stderr)
        try:
            rows.extend(fetch_playlist_tracks(sp, playlist["id"], name))
        except spotipy.SpotifyException as err:
            # e.g. 403 for playlists Spotify won't let developer apps read.
            # Rate limits are not SpotifyExceptions here: they raise RateLimited.
            print(f"    skipped ({err.http_status}): {name}", file=sys.stderr)
            skipped.append(name)
    return rows, skipped


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", default="spotify_library.csv", help="CSV output path")
    parser.add_argument("--liked-only", action="store_true", help="Skip playlists, export Liked Songs only")
    parser.add_argument("--max-wait", type=int, default=MAX_WAIT_SECONDS,
                        help="Longest rate-limit wait (seconds) to sit through before giving up")
    args = parser.parse_args()

    try:
        sp = get_client(args.max_wait)

        print("Fetching Liked Songs...", file=sys.stderr)
        rows = fetch_liked_songs(sp)
        skipped = []
        if not args.liked_only:
            print("Fetching playlists...", file=sys.stderr)
            playlist_rows, skipped = fetch_playlists(sp)
            rows.extend(playlist_rows)
    except RateLimited as err:
        sys.exit(f"{err}\nNothing was written; {args.output} is unchanged.")
    except spotipy.SpotifyException as err:
        sys.exit(f"Spotify refused the request: {err}")
    except spotipy.SpotifyOauthError as err:
        sys.exit(f"Login failed: {err}")
    except requests.exceptions.RequestException as err:
        sys.exit(f"Network problem talking to Spotify: {err}\nJust run the script again.")

    tmp_path = args.output + ".part"
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp_path, args.output)

    print(f"Wrote {len(rows)} rows to {args.output}", file=sys.stderr)
    if skipped:
        print(f"Could not read {len(skipped)} playlist(s): {', '.join(skipped)}", file=sys.stderr)


if __name__ == "__main__":
    main()
