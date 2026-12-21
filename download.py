#!/usr/bin/env python3
"""Download tracks listed in a CSV (from export_library.py or
spotify_to_csv.py) with spotdl, organized into per-artist folders.

Requires the `spotdl` CLI on PATH (`pip install spotdl`) and ffmpeg.

Rate limits: spotdl talks to Spotify (metadata) and YouTube (audio), and both
throttle heavy use. So this script:
  * downloads at most --max-per-run tracks (default 300) and then stops --
    run it once a day and a big library trickles in like normal listening;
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
import os
import random
import re
import shutil
import unicodedata
import sys
import time

from rate_limit import OK, THROTTLED, run_with_backoff

# Passed through to yt-dlp: pause 1s between YouTube requests and retry
# throttled requests with exponential sleeps of up to a minute.
YT_DLP_ARGS = "--sleep-requests 1 --retries 15 --retry-sleep exp=1:60"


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


def load_urls(csv_path: str) -> list[str]:
    return [url for url, _ in load_tracks(csv_path)]


def songs_on_disk(output_dir: str) -> set[tuple[str, str]]:
    """Song keys of audio files already in <output_dir>/<artist>/<title>.<ext>."""
    found = set()
    for folder, _, files in os.walk(output_dir):
        artist = os.path.basename(folder)
        for name in files:
            stem, ext = os.path.splitext(name)
            if ext.lower() in AUDIO_EXTENSIONS:
                found.add(song_key(artist, stem))
    return found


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


def main() -> None:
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
    args = parser.parse_args()

    if args.batch_pause_max < args.batch_pause:
        parser.error("--batch-pause-max must be at least --batch-pause")
    if not shutil.which("spotdl"):
        sys.exit("spotdl not found on PATH. Install it with: pip install spotdl")

    tracks = load_tracks(args.csv)
    urls = [url for url, _ in tracks]
    if not urls:
        sys.exit(f"No Spotify track URLs found in the spotify_url column of {args.csv}")

    output_template = f"{args.output_dir}/{{artist}}/{{title}}.{{output-ext}}"
    os.makedirs(args.output_dir, exist_ok=True)
    archive = os.path.join(args.output_dir, ".spotdl_archive.txt")
    failed_log = os.path.join(args.output_dir, ".spotdl_failed.txt")
    key_of = {track_id(url): key for url, key in tracks if key}

    def finished() -> set[str]:
        # Done = recorded in spotdl's archive, or its file is already on disk
        # (downloaded by an interrupted run, an older version, or by hand).
        on_disk = songs_on_disk(args.output_dir)
        return already_downloaded(archive) | {tid for tid, key in key_of.items() if key in on_disk}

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
    todo = [url for url in urls if track_id(url) not in done]
    if done:
        print(f"{len(urls) - len(todo)} of {len(urls)} track(s) already downloaded; skipping them.",
              file=sys.stderr)
    if not todo:
        print("Nothing left to download.", file=sys.stderr)
        return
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
            ]

        def mostly_failed(code, remaining=remaining, attempted=attempted):
            # When YouTube throttles it, spotdl still exits 0 and often prints
            # no 429 -- tracks just fail. So a clean exit where most of what was
            # attempted didn't download means back off. (A non-zero exit with
            # no throttling text is an ordinary error, e.g. ffmpeg missing, and
            # retrying it after a wait would only waste time.)
            left = len(remaining())
            return code == 0 and len(attempted) >= 2 and left > len(attempted) // 2

        status = run_with_backoff(spotdl_cmd, retries=args.retries, base_wait=args.retry_wait,
                                  throttled_by_outcome=mostly_failed)
        left = remaining()
        missing.extend(left)
        failed_now.extend(left)
        if status != OK or left:
            failed_batches.append(i)
        throttled_in_a_row = throttled_in_a_row + 1 if status == THROTTLED else 0
        if throttled_in_a_row >= 2 and i < len(batches):
            not_started = [url for b in batches[i:] for url in b]
            missing.extend(not_started)
            print(f"Still rate-limited after backing off on {throttled_in_a_row} batches in a row; "
                  f"stopping now rather than hammering on ({len(not_started)} track(s) not started).",
                  file=sys.stderr)
            break

    # Remember failures so the next run tries new tracks before retrying these.
    failed_ids = (failed_before | {track_id(u) for u in failed_now}) - finished()
    with open(failed_log, "w", encoding="utf-8") as f:
        f.writelines(f"{t}\n" for t in sorted(failed_ids))

    if missing or failed_batches:
        print(f"Done, but {len(missing)} track(s) did not download (batch(es) {failed_batches}); "
              "see the errors above. They'll be retried after new tracks on the next run.",
              file=sys.stderr)
    else:
        print(f"Downloaded {len(todo)} track(s) into {args.output_dir}/<artist>/", file=sys.stderr)
    if held_back:
        print(f"Per-run limit reached: {held_back} track(s) still to go. "
              "Run the same command again tomorrow to continue.", file=sys.stderr)
    if missing or failed_batches:
        sys.exit(1)


if __name__ == "__main__":
    main()
