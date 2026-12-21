# Spotster

Exports your Spotify Liked Songs and all playlists to a CSV, then downloads
the audio with [spotdl](https://github.com/spotDL/spotify-downloader),
organized into folders named after each track's artist. Also includes a
standalone tool to download YouTube playlists as MP3s with youtube-dl.

## Setup

**Python version:** exporting to CSV (`spotify_to_csv.py`,
`export_library.py`) works on Python 3.9 or newer, including the `python3`
that ships with macOS, and only needs spotipy:

```bash
pip3 install "spotipy>=2.26"
```

Downloading audio (`download.py`, `download_youtube_playlist.py`) needs
Python 3.11 or newer, because current spotdl and yt-dlp require it. On a Mac,
`brew install python` gets you one; then:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # spotipy + spotdl + youtube-dl
```

(The "NotOpenSSLWarning ... LibreSSL" message from macOS's built-in Python is
harmless; a Homebrew Python doesn't print it.)

You'll also need [ffmpeg](https://ffmpeg.org/) installed and on PATH (spotdl
and youtube-dl both use it to transcode audio).

Create a Spotify API app at the
[developer dashboard](https://developer.spotify.com/dashboard), add
`http://127.0.0.1:8080` as a Redirect URI, then copy `.env.example` to `.env`,
fill in your client ID/secret, and export the variables:

```bash
cp .env.example .env
# edit .env
export $(grep -v '^#' .env | xargs)
```

## Quick export: one CSV of everything

`spotify_to_csv.py` is a standalone, single-file version: it only needs
`pip install "spotipy>=2.26"`. Paste your app's Client ID (the Client Secret
is optional) at the top of the file and run:

```bash
python spotify_to_csv.py            # writes my_spotify.csv
```

You get one row per track, with a `type` column (`liked_song`,
`saved_album`, `playlist`), the playlist or album name, artists, album,
release date, duration, ISRC, date added, and the Spotify link. Playlists
Spotify won't let the app read appear with a note, not silently dropped.
Spotify currently requires the app owner to have Premium for developer apps.

## Unique songs and artists

Turn either exporter's CSV into two de-duplicated lists, `songs.csv` (each
song once, however many playlists or releases it's on, with a liked flag and
the playlists it's in) and `artists.csv` (each artist once, with song
counts). Podcast episodes go to `episodes.csv`.

```bash
python3 unique_lists.py spotify_library.csv
```

`songs.csv` works as input to `download.py`, so each song downloads once.

## Rate limits

Every script here is built to cope with Spotify and YouTube throttling:

- **Exporters** (`spotify_to_csv.py`, `export_library.py`) pace Spotify API
  calls (about 5 per second). On HTTP 429 they print how long Spotify asked
  them to wait, wait exactly that long, and retry. If Spotify asks for more
  than an hour (`MAX_WAIT_SECONDS`, or `--max-wait` for `export_library.py`)
  they stop with a message saying when to try again, and your previous CSV
  is left untouched. A rate limit is never mistaken for an unreadable playlist.
- **Downloaders** (`download.py`, `download_youtube_playlist.py`) go slowly
  on purpose. `download.py` attempts at most 300 tracks per run
  (`--max-per-run`), then stops and says how many are left: run it once a
  day and a big library trickles in like normal listening. Between batches
  it pauses a random 20-90 seconds (random 30-120 seconds between YouTube
  playlists), and yt-dlp paces its own requests.
- **Hands-off mode:** add `--daily` and leave the terminal open. It downloads
  up to `--max-per-run` songs, waits until about the same time the next day
  (plus a random 0-60 minutes), and repeats until every song has had a try,
  then stops. On a Mac, prefix it with `caffeinate -i` so the computer doesn't
  sleep through the schedule:

  ```bash
  caffeinate -i python download.py songs.csv -o Music --format mp3 --daily
  ```

  Every song gets one try; songs caught in a rate-limit block get another
  go the next day. Ctrl-C stops it at any time, and running the same command
  again picks up where it left off. If YouTube blocks every download for 3
  days in a row, it stops and asks you to try again later.
- When a run shows throttling (HTTP 429, "Too Many Requests", YouTube's "not
  a bot" or "try again later"), or when most of a spotdl batch fails, they
  wait roughly 1, 2, then 4 minutes (randomized; 2, 4, 8 for YouTube, which is
  stopped at the first sign of throttling) and retry only what hasn't
  finished. If the block outlasts every retry, they stop and tell you to try
  later. Ordinary errors (a missing ffmpeg, a song that isn't on YouTube) are
  reported straight away, not waited on.
- Songs already downloaded are never sent to spotdl again, so they cost no
  Spotify or YouTube requests. `download.py` keeps an index of the Music
  folder (`.spotdl_index.json`): it reads the Spotify link spotdl embeds in
  each file's tags once, then only re-reads files that are new or changed.
  A song counts as downloaded if it's in spotdl's archive
  (`.spotdl_archive.txt`), its Spotify ID is in a file's tags, or a file
  with its artist and title exists (renamed files, interrupted runs, older
  versions of the script, files copied in by hand); those are added to the
  archive. A
  song that appears more than once (another release, an extra featured
  artist) is only fetched once. The YouTube downloader's archive is
  `.youtube_archive.txt`, so every run skips what already finished. Tracks
  that failed are listed in `.spotdl_failed.txt` and retried only after all
  new tracks have been tried, so they don't eat each day's allowance.

Tune with `--max-per-run`, `--batch-pause`/`--batch-pause-max`, `--threads`,
`--retries`, `--retry-wait` (`download.py`) and `--sleep`, `--retries`, `--retry-wait`
(`download_youtube_playlist.py`).

## Usage

1. Export the CSV (opens a browser once to authorize; caches the token after):

   ```bash
   python export_library.py -o spotify_library.csv
   # or: python export_library.py --liked-only
   ```

2. Download everything with spotdl into `Music/<Artist>/<Title>.mp3`:

   ```bash
   python download.py spotify_library.csv -o Music --format mp3
   ```

Both scripts are safe to re-run: the export only replaces the CSV once it
finishes, and spotdl skips tracks already in the output folder's archive.

## YouTube playlists

Download one or more YouTube playlists as MP3s into
`Music/<uploader>/<title>.mp3`:

```bash
python download_youtube_playlist.py "https://www.youtube.com/playlist?list=..." -o Music
```

Pass multiple playlist URLs to download them all in one run. youtube-dl is
largely unmaintained and can fall behind YouTube's changes; if downloads
fail, install the actively-maintained drop-in replacement
[yt-dlp](https://github.com/yt-dlp/yt-dlp) (`pip install yt-dlp`) and pass
`--downloader yt-dlp`.
