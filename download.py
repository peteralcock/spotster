#!/usr/bin/env python3
"""Download tracks listed in a CSV (from export_library.py) with spotdl,
organized into per-artist folders.

Requires the `spotdl` CLI on PATH (`pip install spotdl`) and ffmpeg.
"""
import argparse
import csv
import shutil
import subprocess
import sys


def load_urls(csv_path: str) -> list[str]:
    urls, seen = [], set()
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            url = row.get("spotify_url")
            if url and url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def chunks(items: list[str], size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", help="CSV file produced by export_library.py")
    parser.add_argument("-o", "--output-dir", default="Music", help="Base download directory")
    parser.add_argument("-f", "--format", default="mp3", help="Audio format (mp3, flac, m4a, ...)")
    parser.add_argument("--batch-size", type=int, default=20, help="Tracks per spotdl invocation")
    args = parser.parse_args()

    if not shutil.which("spotdl"):
        sys.exit("spotdl not found on PATH. Install it with: pip install spotdl")

    urls = load_urls(args.csv)
    if not urls:
        sys.exit(f"No spotify_url entries found in {args.csv}")

    output_template = f"{args.output_dir}/{{artist}}/{{title}}.{{output-ext}}"
    total_batches = (len(urls) + args.batch_size - 1) // args.batch_size
    failures = []

    for i, batch in enumerate(chunks(urls, args.batch_size), start=1):
        print(f"[{i}/{total_batches}] downloading {len(batch)} track(s)...", file=sys.stderr)
        result = subprocess.run(
            [
                "spotdl", "download", *batch,
                "--output", output_template,
                "--format", args.format,
            ]
        )
        if result.returncode != 0:
            failures.append(i)

    if failures:
        print(f"Done, but batch(es) {failures} reported errors above.", file=sys.stderr)
        sys.exit(1)
    print(f"Downloaded {len(urls)} track(s) into {args.output_dir}/<artist>/", file=sys.stderr)


if __name__ == "__main__":
    main()
