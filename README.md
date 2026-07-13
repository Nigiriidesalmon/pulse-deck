# Pulse Deck

Pulse Deck is a local, browser-based experiment for playing a personal music
library with automatic track selection and lightweight DJ-style transitions.
It is designed for Windows, runs entirely on the local machine, and keeps the
audio files under the user's control.

This is not a Spotify replacement or a trained AI DJ. The current goal is a
small and understandable automatic mixer that is pleasant to watch, easy to
run, and conservative with system resources.

## What it does

- Groups local audio by folders such as `downloads/DNB` or `downloads/HOUSE`.
- Shows the current track, next track, queue, timing and mix plan.
- Offers spectrum, waveform and radial visualizers.
- Uses analyzed BPM, energy and Camelot key when a feature database exists.
- Plans transitions on beat/phrase boundaries.
- Applies small pitch-preserving tempo corrections, equal-power fades, a bass
  swap and a final limiter.
- Shares one FFmpeg process between browser tabs.
- Opens two tracks by default and enforces a hard limit of three.

## Current limits

- Track structure such as drops, breakdowns and vocal sections is not detected.
- Transition choices are heuristic; there is no trained machine-learning model.
- The bounded stream renders a short two- or three-track program, then the web
  player reconnects for another program.
- Audio analysis can be CPU intensive and should be run separately from a live
  stream.
- The legacy SuperCollider research prototype is still included, but it is not
  required by the Windows web player.

## Requirements

- Windows 10/11 or a recent Linux distribution.
- Python 3.11 or newer.
- FFmpeg on `PATH`, or the bundled fallback supplied by `imageio-ffmpeg`.
- Audio files that you own or are licensed to use.

## Quick start on Windows

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Create genre folders and add your own audio:

```text
downloads/
  DNB/
    example.mp3
  HOUSE/
    another-track.flac
```

Start Pulse Deck:

```powershell
python web_stream.py
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080), choose a genre and press
**TUNE IN**. Without an analysis database, Pulse Deck uses shuffle mode.

## Smart ordering

Install the optional analysis dependencies:

```powershell
python -m pip install -r requirements-analysis.txt
```

Analyze the local library while the stream is stopped:

```powershell
python scan_library.py --music downloads --db dj_features.db
```

The generated database is local and ignored by Git. Existing results are reused
on later scans unless `--force` is supplied.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `DJ_HOST` | `127.0.0.1` | Address used by the web server. |
| `DJ_PORT` | `8080` | Web server port. |
| `DJ_STREAM_MODE` | `auto` | `files`, `jack`, or automatic selection. |
| `DJ_MIX_WINDOW` | `2` | Tracks opened together; values above `3` are rejected. |

To use another port:

```powershell
$env:DJ_PORT="8090"
python web_stream.py
```

Setting `DJ_HOST=0.0.0.0` exposes the unauthenticated player to the local
network. Keep the default unless network access is intentional.

## Spotify metadata helper

`spotify_playlist_importer.py` can read playlist metadata and create genre
folders. It does not download songs.

```powershell
$env:SPOTIFY_CLIENT_ID="..."
$env:SPOTIFY_CLIENT_SECRET="..."
python spotify_playlist_importer.py "SPOTIFY_PLAYLIST_URL" --out downloads
```

Place legally obtained audio into the generated folders yourself.

## Tests

The default suite is lightweight and does not analyze music or start a live
FFmpeg mix:

```powershell
python -m unittest -q test_mix_engine.py test_shared_stream.py test_web_stream.py
python -m compileall -q web_stream.py mix_engine.py shared_stream.py
```

## Active architecture

```text
Browser UI
    |
FastAPI server (web_stream.py)
    |
Queue and transition planner (mix_engine.py)
    |
One bounded FFmpeg process (shared_stream.py)
    |
Local MP3 stream
```

The older files `main.py`, `audio_client.py`, `audio_server.scd`,
`mood_engine.py` and `track_selector.py` belong to the original research path.
Install `requirements-legacy.txt` only when working on that path.

## Responsible use

Pulse Deck contains no music and must not be used to publish or redistribute
copyrighted recordings without permission. Local libraries, generated feature
databases, playlist URLs and credentials are excluded from the repository.

## License

MIT. See [LICENSE](LICENSE).
