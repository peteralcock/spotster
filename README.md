<p align="center">
  <img src="assets/splash.png" alt="spotster: Spotify → CSV → MP3. Export your whole Spotify library, then download it as MP3s, gently, a day at a time." width="100%">
</p>

# spotster

Export your whole Spotify library (Liked Songs, saved albums and every
playlist) to a CSV, boil it down to one list of unique songs and artists,
then download the songs as MP3s into `Music/<Artist>/<Title>.mp3`, slowly
enough that nobody minds.

- **Exports everything** through Spotify's official Web API, including
  Spotify's 2026 API changes.
- **De-duplicates**: one row per song, however many playlists or releases it
  appears on, plus a ranked list of artists.
- **Downloads politely**: random pauses, a daily cap, and backoff when Spotify
  or YouTube says "slow down".
- **Resumes anywhere**: songs you already have are never fetched again, and
  `--daily` mode finishes a big library over a few weeks by itself.

> spotster is an independent project. It is not affiliated with, endorsed by
> or connected to Spotify or YouTube.

## Contents

- [Quick start](#quick-start)
- [The scripts](#the-scripts)
- [Exporting your library](#exporting-your-library)
- [Unique songs and artists](#unique-songs-and-artists)
- [Downloading MP3s](#downloading-mp3s)
- [Rate limits and resuming](#rate-limits-and-resuming)
- [YouTube playlists](#youtube-playlists)
- [Troubleshooting](#troubleshooting)
- [Be considerate](#be-considerate)

## Quick start

**1. Install.** Exporting works on Python 3.9 or newer (including the
`python3` that ships with macOS). Downloading needs **Python 3.11+** and
[ffmpeg](https://ffmpeg.org/), because current spotdl and yt-dlp require
them. On a Mac:

```bash
brew install python ffmpeg
```

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
```

**2. Create a Spotify app** (once) at the
[developer dashboard](https://developer.spotify.com/dashboard): tick
**Web API** and add this exact Redirect URI: `http://127.0.0.1:8080`. Spotify
currently requires the app owner to have **Premium**.

**3. Export your library.** Paste the app's Client ID into `CLIENT_ID` at the
top of `spotify_to_csv.py`, then:

```bash
python spotify_to_csv.py my_spotify.csv
```

A browser opens once for you to approve access; the login is cached after
that.

**4. Make the unique song list:**

```bash
python unique_lists.py my_spotify.csv
```

**5. Download**, 300 songs a day, hands-off, until it's done:

```bash
caffeinate -i python download.py songs.csv -o Music --daily
```

(`caffeinate -i` keeps a Mac from dozing off while it runs; leave it out on
other systems.)

## The scripts

| Script | What it does |
| --- | --- |
| `spotify_to_csv.py` | Single-file exporter: Liked Songs, saved albums and every playlist into one CSV. Only needs spotipy. |
| `export_library.py` | Exporter configured with environment variables; Liked Songs and playlists, in the CSV format `download.py` started with. |
| `unique_lists.py` | Turns either export into `songs.csv` and `artists.csv` (plus `episodes.csv` if it finds podcast episodes). |
| `download.py` | Downloads the songs in a CSV with [spotdl](https://github.com/spotDL/spotify-downloader), rate-limit aware and resumable. |
| `download_youtube_playlist.py` | Downloads whole YouTube playlists as MP3s with youtube-dl or yt-dlp. |
| `rate_limit.py` | Shared helper: runs a downloader, spots throttling in its output, backs off and retries. |

## Exporting your library

### `spotify_to_csv.py` (recommended)

Put your Client ID in `CLIENT_ID` at the top of the file, or set
`SPOTIPY_CLIENT_ID`. The Client Secret is optional: without it the script
logs in with PKCE.

```bash
python spotify_to_csv.py                 # writes my_spotify.csv
python spotify_to_csv.py library.csv     # or pick the file name
```

One row per track, with columns `type` (`liked_song`, `saved_album` or
`playlist`), `collection` (playlist or album name), `collection_owner`,
`position`, `track`, `artists` (separated by `; `), `album`,
`release_date`, `duration`, `explicit`, `isrc`, `added_at`, `spotify_url`
and `note`. A playlist Spotify won't let the app read gets a row with a note
saying so, not silently dropped.

### `export_library.py`

Reads `SPOTIPY_CLIENT_ID`, `SPOTIPY_CLIENT_SECRET` and
`SPOTIPY_REDIRECT_URI` from the environment (see `.env.example`):

```bash
cp .env.example .env    # then fill it in
export $(grep -v '^#' .env | xargs)
python export_library.py -o spotify_library.csv
python export_library.py --liked-only    # Liked Songs only
```

It prints a login link instead of opening a browser: open it, approve, and
paste back the address you're sent to.

Columns: `source`, `track_name`, `artists`, `album`, `spotify_id`,
`spotify_url`, `duration_ms`, `added_at`. Playlists it can't read are skipped
and listed at the end.

Both exporters only replace the CSV once the export has finished, so a
failed or interrupted run never leaves you with half a file.

## Unique songs and artists

```bash
python unique_lists.py my_spotify.csv            # writes into the current folder
python unique_lists.py my_spotify.csv -o lists   # or into lists/
```

- **`songs.csv`**: each song once, however many playlists it's in or
  releases it's on (album, compilation, deluxe edition...). Songs are matched
  on title + artists, ignoring case, spacing and artist order. Columns:
  `title`, `artists`, `album`, `duration`, `liked`, `playlist_count`,
  `playlists`, `first_added`, `spotify_url`.
- **`artists.csv`**: each artist once, most songs first, with `songs`,
  `liked_songs` and `playlist_count`. Names containing commas ("Earth, Wind &
  Fire") stay whole.
- **`episodes.csv`**: podcast episodes found in playlists, kept out of the
  other two lists (only written if there are any).

`songs.csv` is the best input for `download.py`: each song downloads once.

## Downloading MP3s

```bash
python download.py songs.csv -o Music                # one session of up to 300 songs
python download.py songs.csv -o Music --daily        # keep going, a session a day
python download.py songs.csv -o Music --max-per-run 0  # everything in one go (riskier)
python download.py songs.csv -o Music --retry-failed   # just the songs that failed before
```

For each song, spotdl looks up the details on Spotify (anonymously, through
spotdl's own client, not your account or app), finds the best match on **YouTube Music**
(falling back to regular YouTube, then Bandcamp, for songs YouTube Music
doesn't have), downloads
it with yt-dlp (not logged in), converts it with ffmpeg and tags the MP3 with
title, artists, album, cover art and, where it can find them, lyrics. Files
land in `Music/<first artist>/<title>.mp3`.

Worth knowing:

- **Quality is YouTube Music's**: spotdl makes 128 kbps MP3s by default, and
  YouTube Music's source is only about 128-160 kbps, so a higher bitrate
  wouldn't sound better.
- **Occasionally you'll get a different version** (live, remaster, cover)
  when YouTube Music has no exact match.
- **Songs none of the sources have fail**, and are listed with title,
  artists, album and Spotify link in **`Music/not_downloaded.csv`**. The list
  is updated after every session, and songs drop off it once they download.
  To retry just those songs (for example with more sources), run
  `python download.py songs.csv -o Music --retry-failed`.
- **Choose the sources** with `--sources`, in order of preference, from
  `youtube-music`, `youtube`, `bandcamp` and `soundcloud`. SoundCloud is off
  by default because spotdl connects to it at start-up, and if it can't be
  reached spotdl won't start at all:
  `--sources youtube-music youtube bandcamp soundcloud`.

| Option | Default | Meaning |
| --- | --- | --- |
| `-o`, `--output-dir` | `Music` | Where the music goes |
| `-f`, `--format` | `mp3` | Audio format (`mp3`, `m4a`, `flac`, `opus`...) |
| `--max-per-run` | `300` | Songs to attempt per session (`0` = no limit) |
| `--daily` | off | After each session, wait until about the same time tomorrow and continue until done |
| `--sources` | `youtube-music youtube bandcamp` | Where to look for each song, in order |
| `--retry-failed` | off | Only retry the songs in `not_downloaded.csv` |
| `--batch-size` | `20` | Songs per spotdl call |
| `--batch-pause`, `--batch-pause-max` | `20`, `90` | Random pause between batches, in seconds |
| `--threads` | `2` | spotdl download threads |
| `--retries`, `--retry-wait` | `3`, `60` | Re-runs of a rate-limited batch, and the first wait in seconds (doubles each time) |

## Rate limits and resuming

Every script is built to back off when asked.

**Exporters** pace Spotify API calls (about 5 per second). On HTTP 429 they
print how long Spotify asked them to wait, wait that long and retry. If
Spotify asks for more than an hour (`MAX_WAIT_SECONDS`, or `--max-wait` for
`export_library.py`), they stop and say when to try again, leaving your
previous CSV untouched.

**`download.py`** goes slowly on purpose
(`download_youtube_playlist.py` paces itself differently; see
[YouTube playlists](#youtube-playlists)):

- At most 300 songs per session, with a random 20-90 second pause between
  batches; yt-dlp also spaces out its own requests.
- When a batch shows throttling (HTTP 429, "Too Many Requests", YouTube's
  "not a bot" or "try again later"), or most of it fails, it waits roughly
  1, 2, then 4 minutes (randomized) and retries only the unfinished songs.
- If two batches in a row are still blocked after every retry, it stops for
  the session and tells you to try later. Ordinary errors (no ffmpeg, a song
  that isn't on YouTube) are reported straight away, not waited on.

**`--daily` mode** runs a session, waits until about the same time the next
day (plus a random 0-60 minutes) and repeats until every song has had a try.
Songs caught in a rate-limit block get another go the next day. If rate
limits stop it downloading anything for 3 days in a row, it stops and asks you
to try again later. It checks the clock every minute, so a Mac that slept just carries on
when it wakes.

**Nothing you already have is fetched again.** `download.py` keeps an index of the Music
folder (`Music/.spotdl_index.json`) built from the Spotify link spotdl writes
into each file's tags, and only re-reads files that are new or changed. A song
counts as downloaded if it's in spotdl's archive (`Music/.spotdl_archive.txt`),
its Spotify ID is in a file's tags, or a file with its artist and title
exists, so renamed files, interrupted runs and files you copied in (if spotdl
made them, or they're named `Artist/Title.mp3`) are all skipped without a
single Spotify or YouTube request. Songs that failed are
retried only after all new ones, so they don't use up a day's allowance.

**Stop whenever you like.** Ctrl-C stops `download.py` cleanly (spotdl is
stopped too), and running the same command again skips everything already
downloaded. A song being converted at that moment can be left cut short;
delete it to have it fetched again. The exporters start over on their next
run.

## YouTube playlists

```bash
python download_youtube_playlist.py "https://www.youtube.com/playlist?list=..." -o Music
```

Downloads one or more playlists into `Music/<uploader>/<title>.mp3`. It sleeps
a random 3-9 seconds before each video and 30-120 seconds between playlists,
keeps an archive (`Music/.youtube_archive.txt`) so re-runs skip finished
videos, and at the first sign of throttling stops, waits (2, 4, then 8
minutes) and resumes. Tune with `--sleep`, `--retries` and `--retry-wait`.

youtube-dl is largely unmaintained; if downloads fail, add
`--downloader yt-dlp` (`requirements.txt` already installs yt-dlp along with
spotdl).

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `TypeError: unsupported operand type(s) for \|` | You're on an old copy; `git pull`. Exporting works on Python 3.9+. |
| `NotOpenSSLWarning ... LibreSSL` | Harmless warning from macOS's built-in Python; a Homebrew Python doesn't print it. |
| "Invalid redirect URI" | The app's Redirect URI must be exactly `http://127.0.0.1:8080`. |
| "Active premium subscription required" | Spotify only runs developer apps for owners with Premium. |
| A playlist row says "could not read tracks" | Spotify won't let developer apps read that playlist; everything else exported fine. |
| Many "YT-DLP download error" lines | Run `spotdl --download-deno` once: yt-dlp needs the deno JavaScript runtime for many YouTube downloads. (Needs spotdl 4.5+; `pip install -U spotdl`.) |
| `spotdl not found on PATH` | Activate the virtual environment (`source .venv/bin/activate`) or `pip install spotdl`. |

## Be considerate

Exporting your own library through Spotify's API is what the API is for.
Downloading the audio is different: it comes from YouTube, which breaks
YouTube's terms of service and, depending on where you live, may infringe
copyright even for personal use. spotster keeps the load light and never logs
in to your Google account, but it can't make downloading permitted. If you
have Spotify Premium, offline playlists in the Spotify app are the risk-free
option; for artists you love, buying their music (Bandcamp, iTunes...) gets
you real files and pays them.

---

The banner is `assets/splash.html` rendered to `assets/splash.png` with
`node assets/render_splash.js`. It's laid out at 1280×640 and rendered at 2×
(2560×1280, 2:1 and under 1 MB), so it also works as the repository's social
preview image (Settings → General → Social preview).
