#!/usr/bin/env python3
"""Dump your whole Spotify library -- Liked Songs, saved albums and every
playlist -- into one CSV file.

Setup (once):
  1. pip install "spotipy>=2.26"
  2. Create an app at https://developer.spotify.com/dashboard, select
     "Web API", and add this exact Redirect URI:  http://127.0.0.1:8080
  3. Copy the app's Client ID (and Client Secret, optional) into the
     variables below, or set SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET.

Run:
  python spotify_to_csv.py                 # writes my_spotify.csv
  python spotify_to_csv.py library.csv     # or pick the file name

The first run opens a browser so you can approve access; the login is then
cached in .spotify_token_cache in the folder you run it from. If Spotify
rate-limits you, the script waits as long as Spotify asks before retrying.
"""
import csv
import os
import sys

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth, SpotifyPKCE

# ---- fill these in, or leave blank and use environment variables ----------
CLIENT_ID = ""
CLIENT_SECRET = ""  # optional: leave blank to log in without the secret (PKCE)
REDIRECT_URI = "http://127.0.0.1:8080"  # must match the app's dashboard exactly
# ----------------------------------------------------------------------------

SCOPE = "user-library-read playlist-read-private playlist-read-collaborative"
COLUMNS = [
    "type", "collection", "collection_owner", "position", "track", "artists",
    "album", "release_date", "duration", "explicit", "isrc", "added_at",
    "spotify_url", "note",
]


def connect():
    client_id = CLIENT_ID or os.environ.get("SPOTIPY_CLIENT_ID", "")
    secret = CLIENT_SECRET or os.environ.get("SPOTIPY_CLIENT_SECRET", "")
    if not client_id:
        sys.exit("Set CLIENT_ID at the top of this script (or SPOTIPY_CLIENT_ID).")
    cache = spotipy.CacheFileHandler(cache_path=".spotify_token_cache")
    if secret:
        auth = SpotifyOAuth(client_id, secret, REDIRECT_URI, scope=SCOPE, cache_handler=cache)
    else:
        auth = SpotifyPKCE(client_id, REDIRECT_URI, scope=SCOPE, cache_handler=cache)
    sp = spotipy.Spotify(auth_manager=auth, retries=5, requests_timeout=30)
    me = sp.current_user()  # logs in (browser) before anything is written
    print(f"Logged in as {me.get('display_name') or me.get('id')}", file=sys.stderr)
    return sp


def every_page(sp, page):
    """Yield every item of a paged Spotify result, following 'next' links."""
    while page:
        yield from page.get("items") or []
        page = sp.next(page) if page.get("next") else None


def names(people):
    return ", ".join((p or {}).get("name") or "" for p in people or [])


def mmss(ms):
    return f"{ms // 60000}:{ms // 1000 % 60:02d}" if ms else ""


def row(kind, collection, owner, position, track, added_at="", album=None, note=""):
    album = album or track.get("album") or {}
    return {
        "type": kind,
        "collection": collection or "",
        "collection_owner": owner or "",
        "position": position,
        "track": track.get("name") or "",
        "artists": names(track.get("artists")),
        "album": album.get("name") or "",
        "release_date": album.get("release_date") or "",
        "duration": mmss(track.get("duration_ms")),
        "explicit": "yes" if track.get("explicit") else "",
        "isrc": (track.get("external_ids") or {}).get("isrc") or "",
        "added_at": added_at or "",
        "spotify_url": (track.get("external_urls") or {}).get("spotify") or "",
        "note": note or ("local file" if track.get("is_local") else ""),
    }


def liked_songs(sp):
    for n, saved in enumerate(every_page(sp, sp.current_user_saved_tracks(limit=50)), 1):
        track = (saved or {}).get("track") or (saved or {}).get("item")
        if track:
            yield row("liked_song", "Liked Songs", "", n, track, saved.get("added_at"))


def saved_albums(sp):
    for saved in every_page(sp, sp.current_user_saved_albums(limit=50)):
        album = (saved or {}).get("album") or (saved or {}).get("item")
        if not album:
            continue
        title, artist = album.get("name"), names(album.get("artists"))
        n = 0
        try:
            tracks = album.get("tracks") or sp.album_tracks(album["id"], limit=50)
            for n, track in enumerate(every_page(sp, tracks), 1):
                if track:
                    yield row("saved_album", title, artist, n, track,
                              saved.get("added_at"), album=album)
            if n == 0:
                yield row("saved_album", title, artist, "", {}, album=album,
                          note="no tracks returned")
        except spotipy.SpotifyException as err:
            print(f"    could not read all of album {title} ({err.http_status})", file=sys.stderr)
            yield row("saved_album", title, artist, "", {}, album=album,
                      note=f"could not read all tracks (HTTP {err.http_status})")


def playlists(sp):
    for pl in every_page(sp, sp.current_user_playlists(limit=50)):
        if not pl:
            continue
        name = pl.get("name") or ""
        owner = (pl.get("owner") or {}).get("display_name") or (pl.get("owner") or {}).get("id")
        print(f"  playlist: {name}", file=sys.stderr)
        n = 0
        try:
            page = sp.playlist_items(pl["id"], limit=50, additional_types=("track", "episode"))
            for n, entry in enumerate(every_page(sp, page), 1):
                track = (entry or {}).get("item") or (entry or {}).get("track")
                if track:
                    yield row("playlist", name, owner, n, track, entry.get("added_at"))
            if n == 0:
                yield row("playlist", name, owner, "", {}, note="empty playlist")
        except spotipy.SpotifyException as err:
            print(f"    could not read all of {name} ({err.http_status})", file=sys.stderr)
            what = "all tracks" if n else "tracks"
            yield row("playlist", name, owner, "", {},
                      note=f"could not read {what} (HTTP {err.http_status})")


def export(sp, out_path):
    tmp_path = out_path + ".part"  # only renamed to out_path once complete
    total = 0
    with open(tmp_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for label, source in (("Liked Songs", liked_songs),
                              ("saved albums", saved_albums),
                              ("playlists", playlists)):
            print(f"Fetching {label}...", file=sys.stderr)
            count = 0
            for r in source(sp):
                writer.writerow(r)
                count += 1
            print(f"  {count} rows", file=sys.stderr)
            total += count
    os.replace(tmp_path, out_path)
    print(f"Done: {total} rows written to {out_path}", file=sys.stderr)


def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else "my_spotify.csv"
    try:
        export(connect(), out_path)
    except spotipy.SpotifyException as err:
        hint = ""
        if err.http_status == 403 and "premium" in str(err).lower():
            hint = ("\nSpotify only lets developer apps run for owners with an "
                    "active Premium subscription.")
        elif err.http_status == 403:
            hint = ("\nIf you aren't the app's owner, add your Spotify account under "
                    "User Management in the app's dashboard.")
        sys.exit(f"Spotify refused the request: {err}{hint}")
    except spotipy.SpotifyOauthError as err:
        sys.exit(f"Login failed: {err}\nCheck the Client ID/Secret and that the app's "
                 f"Redirect URI is exactly {REDIRECT_URI}")
    except requests.exceptions.RequestException as err:
        sys.exit(f"Network problem talking to Spotify: {err}\nJust run the script again.")


if __name__ == "__main__":
    main()
