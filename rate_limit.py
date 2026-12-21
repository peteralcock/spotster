"""Run a downloader CLI (spotdl, youtube-dl, yt-dlp) and retry it with backoff
when it gets rate-limited.

The command's output is streamed to the terminal as it runs, and its error
and warning lines are scanned for signs of throttling (HTTP 429, "Too Many
Requests", YouTube's "confirm you're not a bot" / "try again later", ...).
When throttling shows up we wait (exponentially longer each time) and run the
command again. Pair this with the tool's download archive so a re-run skips
everything that already finished.
"""
from __future__ import annotations

import random
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

# Only lines that *start* like a diagnostic are checked -- "ERROR: ...",
# "WARNING: ...", "SomethingError: ...", "spotipy.SpotifyException: ..." -- so a
# song or video title (which appears mid-line in progress/"Downloaded" lines)
# can never trigger a false alarm.
DIAGNOSTIC_LINE = re.compile(r"^\s*(?:ERROR|WARNING)\b|^\s*[\w.]*(?:Error|Exception|Warning)\b\s*:")
RATE_LIMIT_SIGNS = re.compile(
    r"too many requests|\brate[- ]?limit(?:ed|ing|s)?\b|max retries|retry-after"
    r"|\b(?:http error|http status|status|code)\W{0,3}429\b|\b429 client error"
    r"|not a bot|try again later|content isn.t available"
    r"|could not get song info",  # spotdl: metadata lookup refused (often a Spotify 429)
    re.IGNORECASE,
)


def is_rate_limit_line(line: str) -> bool:
    return bool(DIAGNOSTIC_LINE.search(line) and RATE_LIMIT_SIGNS.search(line))


def run_streaming(cmd: list[str], stop_on_limit: bool = False) -> tuple[int, bool]:
    """Run cmd, echo its output live, return (exit code, looked rate-limited).

    With stop_on_limit, the command is stopped at the first sign of throttling
    instead of carrying on hammering the server for the rest of its queue.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    limited, stopped_early, partial = False, False, ""
    out = sys.stdout.buffer
    try:
        while chunk := proc.stdout.read1(4096):
            out.write(chunk)
            out.flush()
            *lines, partial = re.split(r"[\r\n]", partial + chunk.decode("utf-8", "replace"))
            if any(is_rate_limit_line(line) for line in lines):
                limited = True
                if stop_on_limit:
                    print("\nThrottling detected; stopping this run early.", file=sys.stderr)
                    stopped_early = True
                    break
        limited = limited or is_rate_limit_line(partial)
    except BaseException:  # e.g. Ctrl-C: don't leave the downloader running
        _stop(proc)
        raise
    finally:
        if stopped_early:
            _stop(proc)
        proc.stdout.close()
    return proc.wait(), limited


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


OK, FAILED, THROTTLED = "ok", "failed", "throttled"


def run_with_backoff(make_cmd, retries: int = 3, base_wait: int = 60,
                     stop_on_limit: bool = False, throttled_by_outcome=None) -> str:
    """Run a command; if it got rate-limited, wait base_wait, 2*base_wait, ... and rerun.

    make_cmd is either the command (a list) or a function returning it, which
    is called before every attempt so a retry can leave out finished work; if
    it returns None there is nothing left to do. throttled_by_outcome, if
    given, is called with the exit code after a run that printed no
    throttling signs and may return True to say the results look throttled.
    Returns OK, FAILED (an ordinary error: retrying won't help) or THROTTLED
    (still rate-limited after every retry).
    """
    for attempt in range(retries + 1):
        cmd = make_cmd() if callable(make_cmd) else make_cmd
        if cmd is None:
            return OK
        code, limited = run_streaming(cmd, stop_on_limit)
        if not limited and throttled_by_outcome is not None:
            limited = throttled_by_outcome(code)
        if not limited:
            return OK if code == 0 else FAILED
        if attempt == retries:
            print(f"Still rate-limited after {retries} retries; giving up for now. "
                  "Re-run later: finished downloads are skipped.", file=sys.stderr)
            return THROTTLED
        wait = round(base_wait * 2 ** attempt * random.uniform(0.8, 1.25))  # jittered
        resume = datetime.now() + timedelta(seconds=wait)
        print(f"Rate-limited; waiting {wait}s (until {resume:%H:%M:%S}) before retry "
              f"{attempt + 1}/{retries}...", file=sys.stderr)
        time.sleep(wait)
    return THROTTLED
