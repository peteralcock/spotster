#!/usr/bin/env python3
"""Download one or more YouTube playlists as MP3s with youtube-dl,
organized into folders named after each video's uploader/channel.

Requires the `youtube-dl` CLI on PATH (`pip install youtube-dl`) and ffmpeg.
youtube-dl is largely unmaintained; if it fails to extract videos, install
yt-dlp instead (`pip install yt-dlp`) and pass --downloader yt-dlp — it's a
drop-in, actively-maintained replacement with the same options used here.
"""
import argparse
import shutil
import subprocess
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("playlist_url", nargs="+", help="One or more YouTube playlist URLs")
    parser.add_argument("-o", "--output-dir", default="Music", help="Base download directory")
    parser.add_argument("-f", "--audio-format", default="mp3", help="Audio format (mp3, m4a, opus, ...)")
    parser.add_argument("-q", "--audio-quality", default="0", help="youtube-dl audio quality (0 = best)")
    parser.add_argument("--downloader", default="youtube-dl", help="Binary to invoke (youtube-dl or yt-dlp)")
    args = parser.parse_args()

    if not shutil.which(args.downloader):
        sys.exit(
            f"{args.downloader} not found on PATH. Install it with: "
            f"pip install {args.downloader}"
        )

    output_template = f"{args.output_dir}/%(uploader)s/%(title)s.%(ext)s"
    failures = []

    for i, url in enumerate(args.playlist_url, start=1):
        print(f"[{i}/{len(args.playlist_url)}] downloading playlist: {url}", file=sys.stderr)
        result = subprocess.run(
            [
                args.downloader,
                "--yes-playlist",
                "--ignore-errors",
                "-x", "--audio-format", args.audio_format,
                "--audio-quality", args.audio_quality,
                "--add-metadata",
                "--embed-thumbnail",
                "-o", output_template,
                url,
            ]
        )
        if result.returncode != 0:
            failures.append(url)

    if failures:
        print(f"Done, but these playlist(s) reported errors above: {failures}", file=sys.stderr)
        sys.exit(1)
    print(f"Downloaded {len(args.playlist_url)} playlist(s) into {args.output_dir}/<uploader>/", file=sys.stderr)


if __name__ == "__main__":
    main()
