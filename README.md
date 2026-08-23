# Spotify Liked Songs / Playlist Downloader

Exports your Spotify Liked Songs and all playlists to a CSV, then downloads
the audio with [spotdl](https://github.com/spotDL/spotify-downloader),
organized into folders named after each track's artist.

## Setup

Requires Python 3.10+.

```bash
pip install -r requirements.txt   # spotipy + spotdl
```

You'll also need [ffmpeg](https://ffmpeg.org/) installed and on PATH (spotdl
uses it to transcode audio).

Create a Spotify API app at the
[developer dashboard](https://developer.spotify.com/dashboard), add
`http://127.0.0.1:8080` as a Redirect URI, then copy `.env.example` to `.env`,
fill in your client ID/secret, and export the variables:

```bash
cp .env.example .env
# edit .env
export $(grep -v '^#' .env | xargs)
```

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
