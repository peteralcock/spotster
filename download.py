#!/usr/bin/env python3
"""Download tracks listed in a CSV (from export_library.py or
spotify_to_csv.py) with spotdl, organized into per-artist folders.

Requires the `spotdl` CLI on PATH (`pip install spotdl`) and ffmpeg.

Rate limits: spotdl talks to Spotify (metadata) and YouTube (audio), and both
throttle heavy use. So this script:
  * downloads at most --max-per-run tracks (default 300) and then stops --
    run it once a day and a big library trickles in like normal listening,
    or add --daily to have it do that by itself until everything's done;
  * works in small batches with a random pause (20-90s by default) between
    them, keeps spotdl's thread count low and makes yt-dlp pace its requests;
  * if a batch shows signs of being rate-limited, waits (about 1, 2, then 4
    minutes) and re-runs just the unfinished tracks.
A download archive in the output folder means every run skips finished
tracks. Tracks that failed before are retried only after new ones.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import shutil
import unicodedata
from datetime import datetime, timedelta
import sys
import time

from rate_limit import OK, THROTTLED, run_with_backoff

# Passed through to yt-dlp: pause 1s between YouTube requests and retry
# throttled requests with exponential sleeps of up to a minute.
YT_DLP_ARGS = "--sleep-requests 1 --retries 15 --retry-sleep exp=1:60"

# spotdl looks for each song in these, in order, and uses the first match:
# YouTube Music has the best matches; the others catch songs it doesn't have.
SOURCES = ["youtube-music", "youtube", "bandcamp", "soundcloud"]
DEFAULT_SOURCES = ["youtube-music", "youtube", "bandcamp"]


AUDIO_EXTENSIONS = {".mp3", ".m4a", ".flac", ".opus", ".ogg", ".wav"}


def song_key(artist: str, title: str) -> tuple[str, str]:
    """Compare names the way they end up as spotdl file names: ignore case,
    punctuation (spotdl strips characters like / ? : from file names) and
    Unicode composition (macOS may store "ó" as "o" + accent)."""
    def simplify(text: str) -> str:
        text = unicodedata.normalize("NFKC", text or "").casefold()
        return "".join(ch for ch in text if ch.isalnum())
    return simplify(artist), simplify(title)


def load_tracks(csv_path: str) -> list[tuple[str, tuple[str, str] | None]]:
    """(spotify_url, song key) per track, each song once. The key is None if
    the CSV has no title/artist columns."""
    tracks, seen_urls, seen_keys = [], set(), set()
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            url = row.get("spotify_url")
            if not url or "/track/" not in url or url in seen_urls:
                continue
            seen_urls.add(url)
            title = row.get("title") or row.get("track_name") or row.get("track") or ""
            artist = (row.get("artists") or "").split(";")[0]  # spotdl's {artist} = first one
            key = song_key(artist, title) if title and artist else None
            if key and key in seen_keys:
                continue  # same song under another Spotify ID (another release)
            if key:
                seen_keys.add(key)
            tracks.append((url, key))
    return tracks


def load_details(csv_path: str) -> dict[str, tuple[str, str, str]]:
    """Track ID -> (title, artists, album), for the human-readable lists."""
    details = {}
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            url = row.get("spotify_url") or ""
            if "/track/" in url:
                title = row.get("title") or row.get("track_name") or row.get("track") or ""
                details.setdefault(track_id(url), (title, row.get("artists") or "",
                                                   row.get("album") or ""))
    return details


def save_failed(output_dir: str, failed_ids: set[str], details: dict) -> None:
    """Record songs that couldn't be downloaded: .spotdl_failed.txt (IDs, for
    the queue) and not_downloaded.csv (title, artists, album, link, for you).
    Songs drop off both lists once they download."""
    with open(os.path.join(output_dir, ".spotdl_failed.txt"), "w", encoding="utf-8") as f:
        f.writelines(f"{t}\n" for t in sorted(failed_ids))
    readable = os.path.join(output_dir, "not_downloaded.csv")
    if not failed_ids:
        if os.path.exists(readable):
            os.remove(readable)
        return
    rows = sorted(((*details.get(t, ("", "", "")), f"https://open.spotify.com/track/{t}")
                   for t in failed_ids), key=lambda r: (r[1].casefold(), r[0].casefold()))
    with open(readable, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["title", "artists", "album", "spotify_url"])
        w.writerows(rows)


def load_urls(csv_path: str) -> list[str]:
    return [url for url, _ in load_tracks(csv_path)]


SPOTIFY_TRACK_URL = re.compile(r"open\.spotify\.com/track/([A-Za-z0-9]+)")


def spotify_id_from_tags(path: str) -> str:
    """The Spotify track ID spotdl embedded in a file's tags ("" if none).
    spotdl stores the song's Spotify URL (ID3 WOAS for MP3, a 'woas' tag for
    M4A/FLAC/Opus/OGG). Needs mutagen, which spotdl installs."""
    try:
        import mutagen
        audio = mutagen.File(path)
    except Exception:  # mutagen missing, or not a readable audio file
        return ""
    if audio is None or not audio.tags:
        return ""
    for value in audio.tags.values():
        for item in value if isinstance(value, list) else [value]:
            text = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(getattr(item, "url", item))
            match = SPOTIFY_TRACK_URL.search(text)
            if match:
                return match.group(1)
    return ""


class DownloadIndex:
    """What's already in the output folder, so finished songs are never sent
    to spotdl (which would look each one up on Spotify before skipping it).

    Every audio file is indexed by the Spotify ID in its tags and by its
    <artist>/<title> name. Results are cached in .spotdl_index.json, keyed by
    path, size and modification time, so each file's tags are read only once
    and later scans just check what changed."""

    def __init__(self, output_dir: str):
        self.output_dir = output_dir
        self.path = os.path.join(output_dir, ".spotdl_index.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            self.cache = {}

    def scan(self) -> tuple[set[str], set[tuple[str, str]]]:
        """(Spotify IDs found in tags, <artist>/<title> keys) of files on disk."""
        ids, keys, fresh, changed = set(), set(), {}, False
        for folder, _, files in os.walk(self.output_dir):
            artist = os.path.basename(folder)
            for name in files:
                stem, ext = os.path.splitext(name)
                if ext.lower() not in AUDIO_EXTENSIONS:
                    continue
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, self.output_dir)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                stamp = [st.st_size, st.st_mtime_ns]
                cached = self.cache.get(rel)
                if cached and cached[:2] == stamp:
                    tid = cached[2]
                else:
                    tid, changed = spotify_id_from_tags(full), True
                fresh[rel] = stamp + [tid]
                if tid:
                    ids.add(tid)
                keys.add(song_key(artist, stem))
        if changed or fresh.keys() != self.cache.keys():
            self.cache = fresh
            tmp = self.path + ".part"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(fresh, f)
            os.replace(tmp, self.path)
        return ids, keys


def songs_on_disk(output_dir: str) -> set[tuple[str, str]]:
    """<artist>/<title> keys of audio files in the output folder."""
    return DownloadIndex(output_dir).scan()[1]


def track_id(url: str) -> str:
    match = re.search(r"/track/([A-Za-z0-9]+)", url)
    return match.group(1) if match else url


def already_downloaded(archive: str) -> set[str]:
    """Track IDs spotdl recorded as finished. Skipping them here (spotdl would
    too, but only after looking each one up on Spotify) saves a request burst
    per finished track on every re-run."""
    if not os.path.exists(archive):
        return set()
    with open(archive, encoding="utf-8") as f:
        return {track_id(line.strip()) for line in f if line.strip()}


def load_ids(path: str) -> set[str]:
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def chunks(items: list[str], size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv", help="CSV file produced by export_library.py or spotify_to_csv.py")
    parser.add_argument("-o", "--output-dir", default="Music", help="Base download directory")
    parser.add_argument("-f", "--format", default="mp3", help="Audio format (mp3, flac, m4a, ...)")
    parser.add_argument("--batch-size", type=int, default=20, help="Tracks per spotdl invocation")
    parser.add_argument("--max-per-run", type=int, default=300,
                        help="Stop after attempting this many tracks; run again tomorrow "
                             "for the next lot (0 = no limit)")
    parser.add_argument("--batch-pause", type=float, default=20,
                        help="Shortest random pause between batches, in seconds")
    parser.add_argument("--batch-pause-max", type=float, default=90,
                        help="Longest random pause between batches, in seconds")
    parser.add_argument("--threads", type=int, default=2,
                        help="spotdl download threads (lower = gentler on rate limits)")
    parser.add_argument("--retries", type=int, default=3,
                        help="Times to re-run a batch that got rate-limited")
    parser.add_argument("--retry-wait", type=int, default=60,
                        help="Seconds before the first re-run; doubles each time")
    parser.add_argument("--sources", nargs="+", default=DEFAULT_SOURCES, choices=SOURCES,
                        metavar="SOURCE",
                        help="Where to look for each song, in order; a song missing from the "
                             "first is looked for in the next. Choices: " + ", ".join(SOURCES) +
                             f". Default: {' '.join(DEFAULT_SOURCES)}. (soundcloud is off by "
                             "default: if SoundCloud can't be reached, spotdl fails to start.)")
    parser.add_argument("--retry-failed", action="store_true",
                        help="Only retry songs that couldn't be downloaded before (listed in "
                             "not_downloaded.csv), e.g. after adding --sources")
    parser.add_argument("--daily", action="store_true",
                        help="Keep going on your own: download up to --max-per-run tracks, wait "
                             "until about the same time tomorrow (plus a random 0-60 min), "
                             "repeat until the whole library is done")
    args = parser.parse_args()

    if args.batch_pause_max < args.batch_pause:
        parser.error("--batch-pause-max must be at least --batch-pause")
    if not shutil.which("spotdl"):
        sys.exit("spotdl not found on PATH. Install it with: pip install spotdl")
    return args


def run_session(args: argparse.Namespace, skip: frozenset = frozenset()) -> dict:
    """Download one run's worth of tracks (up to --max-per-run) and report back.
    Track IDs in `skip` (already tried earlier in a --daily run) are left out."""
    tracks = load_tracks(args.csv)
    urls = [url for url, _ in tracks]
    if not urls:
        sys.exit(f"No Spotify track URLs found in the spotify_url column of {args.csv}")

    output_template = f"{args.output_dir}/{{artist}}/{{title}}.{{output-ext}}"
    os.makedirs(args.output_dir, exist_ok=True)
    archive = os.path.join(args.output_dir, ".spotdl_archive.txt")
    failed_log = os.path.join(args.output_dir, ".spotdl_failed.txt")
    key_of = {track_id(url): key for url, key in tracks if key}
    wanted = {track_id(url) for url in urls}
    index = DownloadIndex(args.output_dir)

    def finished() -> set[str]:
        # Done = recorded in spotdl's archive, or its file is already on disk
        # (downloaded by an interrupted run, an older version, or by hand).
        tagged_ids, on_disk = index.scan()
        return (already_downloaded(archive) | (tagged_ids & wanted)
                | {tid for tid, key in key_of.items() if key in on_disk})

    done = finished()
    adopted = done - already_downloaded(archive)
    if adopted:  # record them so spotdl and later runs know too
        needs_newline = os.path.exists(archive) and os.path.getsize(archive) > 0 and \
            not open(archive, "rb").read().endswith(b"\n")
        with open(archive, "a", encoding="utf-8") as f:
            f.write("\n" if needs_newline else "")
            f.writelines(f"https://open.spotify.com/track/{tid}\n" for tid in sorted(adopted))
        print(f"Found {len(adopted)} already-downloaded song(s) in {args.output_dir} that weren't "
              "in the archive; added them.", file=sys.stderr)
    failed_before = load_ids(failed_log)
    todo = [url for url in urls if track_id(url) not in done and track_id(url) not in skip]
    n_done = sum(track_id(u) in done for u in urls)
    n_skip = sum(track_id(u) in skip and track_id(u) not in done for u in urls)
    if n_done:
        print(f"{n_done} of {len(urls)} track(s) already downloaded; skipping them.",
              file=sys.stderr)
    if n_skip:
        print(f"{n_skip} track(s) already tried earlier in this --daily run without success; "
              "leaving them for now.", file=sys.stderr)
    if not todo:
        print("Nothing left to download.", file=sys.stderr)
        return {"nothing_left": True, "held_back": 0, "missing": 0, "had_errors": False,
                "tried": set(), "blocked": set(), "downloaded": 0}
    if args.retry_failed:
        todo = [url for url in todo if track_id(url) in failed_before]
        print(f"Retrying {len(todo)} song(s) that couldn't be downloaded before.", file=sys.stderr)
        if not todo:
            print("Nothing to retry.", file=sys.stderr)
            return {"nothing_left": True, "held_back": 0, "missing": 0, "had_errors": False,
                    "tried": set(), "blocked": set(), "downloaded": 0}
    # New tracks first; ones that failed on an earlier run go to the back of the queue.
    todo.sort(key=lambda url: track_id(url) in failed_before)
    held_back = 0
    if args.max_per_run > 0 and len(todo) > args.max_per_run:
        held_back = len(todo) - args.max_per_run
        todo = todo[:args.max_per_run]
        print(f"This run: {len(todo)} track(s) (--max-per-run); {held_back} more after that.",
              file=sys.stderr)
    batches = list(chunks(todo, args.batch_size))
    failed_batches, missing, failed_now, throttled_in_a_row = [], [], [], 0
    tried, blocked = set(), set()

    for i, batch in enumerate(batches, start=1):
        if i > 1 and args.batch_pause_max > 0:
            pause = random.uniform(args.batch_pause, args.batch_pause_max)
            print(f"Pausing {pause:.0f}s before the next batch...", file=sys.stderr)
            time.sleep(pause)
        print(f"[{i}/{len(batches)}] downloading {len(batch)} track(s)...", file=sys.stderr)
        attempted = []

        def remaining(batch=batch):
            done_now = finished()
            return [url for url in batch if track_id(url) not in done_now]

        def spotdl_cmd(remaining=remaining, attempted=attempted):
            # Rebuilt before every attempt, so a retry only asks for unfinished tracks.
            todo_now = remaining()
            attempted[:] = todo_now
            if not todo_now:
                return None
            return [
                "spotdl", "download", *todo_now,
                "--output", output_template,
                "--format", args.format,
                "--archive", archive,
                "--threads", str(args.threads),
                "--max-retries", "5",
                "--yt-dlp-args", YT_DLP_ARGS,
                "--audio", *args.sources,
            ]

        def mostly_failed(code, remaining=remaining, attempted=attempted):
            # When YouTube throttles it, spotdl still exits 0 and often prints
            # no 429 -- tracks just fail. So a clean exit where most of what was
            # attempted didn't download means back off. (A non-zero exit with
            # no throttling text is an ordinary error, e.g. ffmpeg missing, and
            # retrying it after a wait would only waste time.)
            if all(track_id(u) in failed_before for u in attempted):
                return False  # songs that failed before failing again isn't news
            left = len(remaining())
            return code == 0 and len(attempted) >= 2 and left > len(attempted) // 2

        status = run_with_backoff(spotdl_cmd, retries=args.retries, base_wait=args.retry_wait,
                                  throttled_by_outcome=mostly_failed)
        left = remaining()
        missing.extend(left)
        if status != THROTTLED:  # a rate-limit block isn't the song's fault
            failed_now.extend(left)
        if status != OK or left:
            failed_batches.append(i)
        if status == THROTTLED:  # not a fair attempt: these get another chance
            blocked.update(track_id(u) for u in batch)
        else:
            tried.update(track_id(u) for u in batch)
        throttled_in_a_row = throttled_in_a_row + 1 if status == THROTTLED else 0
        if throttled_in_a_row >= 2 and i < len(batches):
            not_started = [url for b in batches[i:] for url in b]
            missing.extend(not_started)
            print(f"Still rate-limited after backing off on {throttled_in_a_row} batches in a row; "
                  f"stopping now rather than hammering on ({len(not_started)} track(s) not started).",
                  file=sys.stderr)
            blocked.update(track_id(u) for u in not_started)
            break

    finished_now = finished()
    blocked -= finished_now
    downloaded = len({track_id(u) for u in todo} & finished_now)
    # Remember failures so the next run tries new tracks before retrying these.
    failed_ids = (failed_before | {track_id(u) for u in failed_now}) - finished_now
    save_failed(args.output_dir, failed_ids, load_details(args.csv))

    if missing or failed_batches:
        later = ("Rate-limited ones get another try in the next session; the rest are listed in "
                 f"{args.output_dir}/not_downloaded.csv." if args.daily else
                 f"They're listed in {args.output_dir}/not_downloaded.csv and retried after new "
                 "tracks next time.")
        print(f"Downloaded {downloaded} of {len(todo)}; {len(missing)} track(s) did not download "
              f"(batch(es) {failed_batches}). See the errors above. {later}", file=sys.stderr)
    else:
        print(f"Downloaded {downloaded} track(s) into {args.output_dir}/<artist>/", file=sys.stderr)
    return {"nothing_left": False, "held_back": held_back, "missing": len(missing),
            "had_errors": bool(failed_batches), "tried": tried, "blocked": blocked,
            "downloaded": downloaded}


def wait_until(when: datetime) -> None:
    # Sleep in short steps against the wall clock, so a laptop that sleeps
    # overnight doesn't push the schedule back by however long it slept.
    while (left := (when - datetime.now()).total_seconds()) > 0:
        time.sleep(min(left, 60))


def main() -> None:
    args = parse_args()
    if not args.daily:
        result = run_session(args)
        if result["held_back"]:
            print(f"Per-run limit reached: {result['held_back']} track(s) still to go. Run the "
                  "same command again tomorrow to continue (or add --daily to do that "
                  "automatically).", file=sys.stderr)
        if result["missing"] or result["had_errors"]:
            sys.exit(1)
        return

    day, blocked_days, tried, blocked_sessions = 1, 0, set(), {}
    while True:
        started = datetime.now()
        print(f"\n=== Day {day}: {started:%a %d %b %H:%M} ===", file=sys.stderr)
        result = run_session(args, skip=frozenset(tried))
        tried |= result["tried"]  # each song gets one fair try per --daily run
        given_up = set()
        for tid in result["blocked"]:  # caught in a rate-limit block on 2 days: count as tried
            blocked_sessions[tid] = blocked_sessions.get(tid, 0) + 1
            if blocked_sessions[tid] >= 2:
                given_up.add(tid)
        if given_up:  # record them as failed, so they're reported and retried another time
            tried |= given_up
            failed_log = os.path.join(args.output_dir, ".spotdl_failed.txt")
            save_failed(args.output_dir, load_ids(failed_log) | given_up, load_details(args.csv))
        blocked = result["blocked"] - tried
        if result["nothing_left"] or not (result["held_back"] or blocked):
            # Every remaining song has now had a try (earlier failures last).
            failed = len(load_ids(os.path.join(args.output_dir, ".spotdl_failed.txt")))
            print("\nAll done." + (f" {failed} track(s) couldn't be downloaded; they're listed "
                                    f"in {args.output_dir}/not_downloaded.csv and a normal run "
                                    "retries them." if failed else ""), file=sys.stderr)
            sys.exit(1 if failed else 0)
        # A day is "blocked" only if rate limits stopped it getting anything at all.
        blocked_days = blocked_days + 1 if result["blocked"] and not result["downloaded"] else 0
        if blocked_days >= 3:
            sys.exit("Still rate-limited after 3 days in a row; stopping. Try again in a few "
                     "days -- running the same command picks up where it left off.")
        next_start = started + timedelta(days=1, seconds=random.uniform(0, 3600))
        if next_start <= datetime.now():  # the session itself took over a day
            next_start = datetime.now() + timedelta(seconds=random.uniform(60, 300))
        to_go = result["held_back"] + len(blocked)
        reason = (f"Rate-limited all session, {to_go} track(s) to go" if blocked_days
                  else f"Session done, {to_go} track(s) to go")
        print(f"{reason}. Next session starts {next_start:%a %d %b at %H:%M}. Leave this "
              "running; Ctrl-C to stop (running the command again picks up where it left off).",
              file=sys.stderr)
        wait_until(next_start)
        day += 1


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run the same command again to pick up where it left off.")
