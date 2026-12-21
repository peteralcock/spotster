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
cached in .spotify_token_cache in the folder you run it from.

Rate limits: requests are paced (at most ~5 per second). If Spotify still
answers "429 Too Many Requests", the script prints how long Spotify asked it
to wait, sleeps exactly that long and retries. If Spotify asks for a wait
longer than MAX_WAIT_SECONDS, it stops with a message saying when to try
again, and your previous CSV is left untouched.
"""
from __future__ import annotations

import csv
import logging
import os
import sys
import time
from datetime import datetime, timedelta

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth, SpotifyPKCE
from urllib3.util.retry import Retry

# ---- fill these in, or leave blank and use environment variables ----------
CLIENT_ID = ""
CLIENT_SECRET = ""  # optional: leave blank to log in without the secret (PKCE)
REDIRECT_URI = "http://127.0.0.1:8080"  # must match the app's dashboard exactly
MAX_WAIT_SECONDS = 3600  # longest single rate-limit wait before giving up
# ----------------------------------------------------------------------------

SCOPE = "user-library-read playlist-read-private playlist-read-collaborative"
COLUMNS = [
    "type", "collection", "collection_owner", "position", "track", "artists",
    "album", "release_date", "duration", "explicit", "isrc", "added_at",
    "spotify_url", "note",
]


class RateLimited(Exception):
    """Spotify asked us to back off for longer than we're willing to wait."""


class PatientAdapter(requests.adapters.HTTPAdapter):
    """Transport that paces requests and waits out HTTP 429s visibly.

    Server errors (5xx) are retried a few times with backoff by urllib3. A 429
    is handled here instead of by urllib3, which would otherwise sleep silently
    for whatever Retry-After says (hours, for developer apps). Used for both the
    API calls and the login/token-refresh calls, so every request is covered.
    """

    min_interval = 0.2     # seconds between requests (~5 requests/second)
    max_429_retries = 10   # 429s in a row on one request before giving up

    def __init__(self, max_wait=MAX_WAIT_SECONDS):
        self.max_wait = max_wait
        self._last_request = 0.0
        self.fresh_headers = None  # set by PatientSpotify: re-auth after long waits
        super().__init__(max_retries=Retry(
            total=5, connect=None, read=False, backoff_factor=0.5,
            allowed_methods=frozenset(["GET", "POST", "PUT", "DELETE"]),
            status_forcelist=(500, 502, 503, 504),
            raise_on_status=False,              # hand back the real 5xx, not a fake 429
            respect_retry_after_header=False,   # 429s are handled in send() below
        ))

    def send(self, request, *args, **kwargs):
        for attempt in range(1, self.max_429_retries + 1):
            pause = self._last_request + self.min_interval - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            self._last_request = time.monotonic()
            response = super().send(request, *args, **kwargs)
            if response.status_code != 429:
                return response
            wait = retry_after_seconds(response.headers, attempt)
            resume = datetime.now() + timedelta(seconds=wait)
            if wait > self.max_wait or attempt == self.max_429_retries:
                raise RateLimited(
                    f"Spotify is rate-limiting this app: it asked to wait {wait}s "
                    f"(until about {resume:%Y-%m-%d %H:%M}). Run the script again after that."
                )
            response.close()
            print(f"  Rate-limited by Spotify; waiting {wait}s (until {resume:%H:%M:%S}), "
                  f"retry {attempt}/{self.max_429_retries - 1}...", file=sys.stderr)
            time.sleep(wait)
            if self.fresh_headers:  # the access token may have expired while we waited
                request.headers.update(self.fresh_headers())
        raise AssertionError("unreachable")


def retry_after_seconds(headers, attempt):
    """Seconds Spotify asked us to wait, or exponential backoff if it didn't say."""
    try:
        return max(1, int(float(headers.get("Retry-After"))) + 1)
    except (TypeError, ValueError):
        return min(2 ** attempt, 60)


def patient_session(max_wait=MAX_WAIT_SECONDS):
    """A requests.Session whose every call goes through PatientAdapter."""
    session = requests.Session()
    adapter = PatientAdapter(max_wait)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class PatientSpotify(spotipy.Spotify):
    """spotipy client whose API calls are paced and 429-safe (see PatientAdapter)."""

    def __init__(self, max_wait=MAX_WAIT_SECONDS, **kwargs):
        kwargs.setdefault("requests_timeout", 30)
        kwargs["requests_session"] = patient_session(max_wait)
        super().__init__(**kwargs)
        self._session.get_adapter("https://").fresh_headers = self._auth_headers


def quiet_spotipy_logs():
    # spotipy logs every 429/403 as an ERROR; this script reports those itself.
    logging.getLogger("spotipy").setLevel(logging.CRITICAL)


def connect():
    client_id = CLIENT_ID or os.environ.get("SPOTIPY_CLIENT_ID", "")
    secret = CLIENT_SECRET or os.environ.get("SPOTIPY_CLIENT_SECRET", "")
    if not client_id:
        sys.exit("Set CLIENT_ID at the top of this script (or SPOTIPY_CLIENT_ID).")
    quiet_spotipy_logs()
    cache = spotipy.CacheFileHandler(cache_path=".spotify_token_cache")
    session = patient_session()  # login and token refreshes are rate-limit-safe too
    if secret:
        auth = SpotifyOAuth(client_id, secret, REDIRECT_URI, scope=SCOPE,
                            cache_handler=cache, requests_session=session,
                            requests_timeout=30)
    else:
        auth = SpotifyPKCE(client_id, REDIRECT_URI, scope=SCOPE,
                           cache_handler=cache, requests_session=session,
                            requests_timeout=30)
    sp = PatientSpotify(auth_manager=auth)
    me = sp.current_user()  # logs in (browser) before anything is written
    print(f"Logged in as {me.get('display_name') or me.get('id')}", file=sys.stderr)
    return sp


def every_page(sp, page):
    """Yield every item of a paged Spotify result, following 'next' links."""
    while page:
        yield from page.get("items") or []
        page = sp.next(page) if page.get("next") else None


def names(people):
    return "; ".join((p or {}).get("name") or "" for p in people or [])  # ";" as names can contain ","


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
    try:
        total = write_csv(sp, tmp_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    os.replace(tmp_path, out_path)
    print(f"Done: {total} rows written to {out_path}", file=sys.stderr)


def write_csv(sp, tmp_path):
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
    return total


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
    except RateLimited as err:
        sys.exit(str(err))
    except spotipy.SpotifyOauthError as err:
        sys.exit(f"Login failed: {err}\nCheck the Client ID/Secret and that the app's "
                 f"Redirect URI is exactly {REDIRECT_URI}")
    except requests.exceptions.RequestException as err:
        sys.exit(f"Network problem talking to Spotify: {err}\nJust run the script again.")


if __name__ == "__main__":
    main()
