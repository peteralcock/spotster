#!/usr/bin/env python3
"""Download one or more YouTube playlists as MP3s with youtube-dl,
organized into folders named after each video's uploader/channel.

Requires the `youtube-dl` CLI on PATH (`pip install youtube-dl`) and ffmpeg.
youtube-dl is largely unmaintained; if it fails to extract videos, install
yt-dlp instead (`pip install yt-dlp`) and pass --downloader yt-dlp — it's a
drop-in, actively-maintained replacement with the same options used here.

Rate limits: YouTube throttles heavy downloading (HTTP 429, "confirm you're
not a bot"). This script sleeps a random few seconds before each video,
retries failed requests, and at the first sign of throttling it stops, waits
(2, 4, then 8 minutes by default) and runs the playlist again. A download archive
in the output folder means re-runs skip videos that already finished.
"""
from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
import time

from rate_limit import OK, THROTTLED, run_with_backoff


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("playlist_url", nargs="+", help="One or more YouTube playlist URLs")
    parser.add_argument("-o", "--output-dir", default="Music", help="Base download directory")
    parser.add_argument("-f", "--audio-format", default="mp3", help="Audio format (mp3, m4a, opus, ...)")
    parser.add_argument("-q", "--audio-quality", default="0", help="youtube-dl audio quality (0 = best)")
    parser.add_argument("--downloader", default="youtube-dl", help="Binary to invoke (youtube-dl or yt-dlp)")
    parser.add_argument("--sleep", type=float, default=3,
                        help="Minimum seconds to sleep before each video (randomized up to 3x this)")
    parser.add_argument("--retries", type=int, default=3,
                        help="Times to re-run a playlist that got rate-limited")
    parser.add_argument("--retry-wait", type=int, default=120,
                        help="Seconds before the first re-run; doubles each time")
    args = parser.parse_args()

    if not shutil.which(args.downloader):
        sys.exit(
            f"{args.downloader} not found on PATH. Install it with: "
            f"pip install {args.downloader}"
        )

    os.makedirs(args.output_dir, exist_ok=True)
    output_template = f"{args.output_dir}/%(uploader)s/%(title)s.%(ext)s"
    archive = os.path.join(args.output_dir, ".youtube_archive.txt")

    pacing = ["--retries", "15", "--fragment-retries", "15"]
    if args.sleep > 0:
        pacing += ["--sleep-interval", str(args.sleep), "--max-sleep-interval", str(args.sleep * 3)]
    if "yt-dlp" in os.path.basename(args.downloader):
        # yt-dlp only: also pace metadata requests and back off between retries.
        pacing += ["--sleep-requests", "1", "--retry-sleep", "exp=1:60"]

    failures = []
    for i, url in enumerate(args.playlist_url, start=1):
        if i > 1:
            pause = random.uniform(30, 120)
            print(f"Pausing {pause:.0f}s before the next playlist...", file=sys.stderr)
            time.sleep(pause)
        print(f"[{i}/{len(args.playlist_url)}] downloading playlist: {url}", file=sys.stderr)
        status = run_with_backoff(
            [
                args.downloader,
                "--yes-playlist",
                "--ignore-errors",
                "--download-archive", archive,
                *pacing,
                "-x", "--audio-format", args.audio_format,
                "--audio-quality", args.audio_quality,
                "--add-metadata",
                "--embed-thumbnail",
                "-o", output_template,
                url,
            ],
            retries=args.retries,
            base_wait=args.retry_wait,
            stop_on_limit=True,  # stop at the first 429 instead of hitting the rest of the playlist
        )
        if status != OK:
            failures.append(url)
        if status == THROTTLED and i < len(args.playlist_url):
            # YouTube's block applies to all of them; don't keep hammering it.
            failures.extend(args.playlist_url[i:])
            print("YouTube is still rate-limiting after all retries; stopping before the "
                  "remaining playlist(s).", file=sys.stderr)
            break

    if failures:
        print(f"Done, but these playlist(s) reported errors above: {failures}\n"
              "Re-run the same command later to retry; finished videos are skipped.",
              file=sys.stderr)
        sys.exit(1)
    print(f"Downloaded {len(args.playlist_url)} playlist(s) into {args.output_dir}/<uploader>/", file=sys.stderr)


if __name__ == "__main__":
    main()
