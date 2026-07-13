# Pulse Deck

Pulse Deck is a local browser player for experimenting with automatic track
selection and lightweight DJ-style transitions. It is Windows-friendly, runs
on the user's machine and never uploads the music library.

This is not a Spotify replacement or a trained AI DJ. It is intentionally a
small, understandable automatic mixer with strict resource limits.

## Repository layout

```text
pulse_deck/   Supported player, mixer and optional analysis tools
tests/        Lightweight automated tests
docs/         Platform and implementation notes
legacy/       Archived SuperCollider/LLM research prototype
pyproject.toml
```

There are no executable Python files in the repository root. The supported
entry point is `python -m pulse_deck`.

## Features

- Reads local audio from genre folders such as `downloads/DNB`.
- Shows the current track, next track, queue, timing and mix plan.
- Offers spectrum, waveform and radial visualizers.
- Uses analyzed BPM, energy and Camelot key when a feature database exists.
- Plans transitions on beat and phrase boundaries.
- Applies small pitch-preserving tempo corrections, equal-power fades, a bass
  swap and a final limiter.
- Shares one FFmpeg process between browser tabs.
- Opens two tracks by default and enforces a hard limit of three.

## Current limits

- Drops, breakdowns and vocal sections are not detected.
- Transition choices are heuristic; there is no trained ML model.
- The bounded stream renders a short two- or three-track program, then the web
  player reconnects for another program.
- Audio analysis is CPU intensive and should run separately from a live stream.

## Requirements

- Windows 10/11 or a recent Linux distribution.
- Python 3.11 or newer.
- FFmpeg on `PATH`, or the fallback supplied by `imageio-ffmpeg`.
- Audio files that you own or are licensed to use.

## Quick start

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

Create genre folders and add your own audio:

```text
downloads/
  DNB/
    example.mp3
  HOUSE/
    another-track.flac
```

Start the player:

```powershell
python -m pulse_deck
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080), choose a genre and press
**TUNE IN**. Without an analysis database, Pulse Deck uses shuffle mode.

After installation, the shorter `pulse-deck` command is also available.

## Smart ordering

Install the optional analysis dependencies:

```powershell
python -m pip install -e ".[analysis]"
```

Analyze the library while streaming is stopped:

```powershell
python -m pulse_deck.scan_library --music downloads --db dj_features.db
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

Host and port can also be supplied directly:

```powershell
python -m pulse_deck --host 127.0.0.1 --port 8090
```

Setting `DJ_HOST=0.0.0.0` exposes the unauthenticated player to the local
network. Keep the default unless network access is intentional.

## Spotify metadata helper

The optional helper reads playlist metadata and creates genre folders. It does
not download songs.

```powershell
$env:SPOTIFY_CLIENT_ID="..."
$env:SPOTIFY_CLIENT_SECRET="..."
python -m pulse_deck.spotify_playlist_importer "SPOTIFY_PLAYLIST_URL" --out downloads
```

Install the `analysis` extra first and place legally obtained audio into the
generated folders yourself.

## Tests

The default suite does not analyze music or start a live FFmpeg mix:

```powershell
python -m unittest discover -s tests -q
python -m compileall -q pulse_deck tests
```

## Architecture

```text
Browser UI
    |
FastAPI server (pulse_deck.web)
    |
Queue and transition planner (pulse_deck.mix_engine)
    |
One bounded FFmpeg process (pulse_deck.shared_stream)
    |
Local MP3 stream
```

The unsupported original research path is preserved in [legacy/](legacy/).
Windows implementation notes are in [docs/WINDOWS.md](docs/WINDOWS.md).

## Responsible use

Pulse Deck contains no music and must not be used to publish or redistribute
copyrighted recordings without permission. Local libraries, generated feature
databases, playlist URLs and credentials are excluded from the repository.

## License

MIT. See [LICENSE](LICENSE).
