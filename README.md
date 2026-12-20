# Spotster

Exports your Spotify Liked Songs and all playlists to a CSV, then downloads
the audio with [spotdl](https://github.com/spotDL/spotify-downloader),
organized into folders named after each track's artist. Also includes a
standalone tool to download YouTube playlists as MP3s with youtube-dl.

## Setup

Requires Python 3.10+.

```bash
pip install -r requirements.txt   # spotipy + spotdl + youtube-dl
```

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

Both scripts are idempotent-ish: re-running the export overwrites the CSV,
and spotdl skips files that already exist in the output folder.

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
