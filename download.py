#!/usr/bin/env python3
"""Download tracks listed in a CSV (from export_library.py or
spotify_to_csv.py) with spotdl, organized into per-artist folders.

Requires the `spotdl` CLI on PATH (`pip install spotdl`) and ffmpeg.

Rate limits: spotdl talks to Spotify (metadata) and YouTube (audio), and both
throttle heavy use. This script downloads in small batches with a pause
between them, keeps spotdl's thread count low, makes yt-dlp pace its
requests, and if a batch shows signs of being rate-limited it waits (1, 2,
then 4 minutes by default) and re-runs it. A download archive in the output
folder means re-runs, by this script or by you later, skip finished tracks.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import sys
import time

from rate_limit import OK, THROTTLED, run_with_backoff

# Passed through to yt-dlp: pause 1s between YouTube requests and retry
# throttled requests with exponential sleeps of up to a minute.
YT_DLP_ARGS = "--sleep-requests 1 --retries 15 --retry-sleep exp=1:60"


def load_urls(csv_path: str) -> list[str]:
    urls, seen = [], set()
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            url = row.get("spotify_url")
            if url and "/track/" in url and url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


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
    parser.add_argument("--batch-pause", type=float, default=10,
                        help="Seconds to pause between batches (rate-limit courtesy)")
    parser.add_argument("--threads", type=int, default=2,
                        help="spotdl download threads (lower = gentler on rate limits)")
    parser.add_argument("--retries", type=int, default=3,
                        help="Times to re-run a batch that got rate-limited")
    parser.add_argument("--retry-wait", type=int, default=60,
                        help="Seconds before the first re-run; doubles each time")
    args = parser.parse_args()

    if not shutil.which("spotdl"):
        sys.exit("spotdl not found on PATH. Install it with: pip install spotdl")

    urls = load_urls(args.csv)
    if not urls:
        sys.exit(f"No Spotify track URLs found in the spotify_url column of {args.csv}")

    output_template = f"{args.output_dir}/{{artist}}/{{title}}.{{output-ext}}"
    os.makedirs(args.output_dir, exist_ok=True)
    archive = os.path.join(args.output_dir, ".spotdl_archive.txt")
    done = already_downloaded(archive)
    todo = [url for url in urls if track_id(url) not in done]
    if done:
        print(f"{len(urls) - len(todo)} of {len(urls)} track(s) already downloaded; skipping them.",
              file=sys.stderr)
    if not todo:
        print("Nothing left to download.", file=sys.stderr)
        return
    batches = list(chunks(todo, args.batch_size))
    failed_batches, missing, throttled_in_a_row = [], [], 0

    for i, batch in enumerate(batches, start=1):
        if i > 1 and args.batch_pause > 0:
            time.sleep(args.batch_pause)
        print(f"[{i}/{len(batches)}] downloading {len(batch)} track(s)...", file=sys.stderr)
        attempted = []

        def remaining(batch=batch):
            done_now = already_downloaded(archive)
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

    if missing or failed_batches:
        print(f"Done, but {len(missing)} track(s) did not download (batch(es) {failed_batches}); "
              "see the errors above. Re-run the same command later to retry them; "
              "finished tracks are skipped.", file=sys.stderr)
        sys.exit(1)
    print(f"Downloaded {len(todo)} track(s) into {args.output_dir}/<artist>/", file=sys.stderr)


if __name__ == "__main__":
    main()
