# Windows implementation notes

The original project used SuperCollider and JACK on Linux. Pulse Deck's active
Windows path uses local audio files and a bounded FFmpeg process instead.

## Process model

- `pulse_deck.web` serves the panel and the MP3 endpoint.
- `pulse_deck.mix_engine` plans a small two- or three-track FFmpeg graph.
- `pulse_deck.shared_stream` broadcasts one FFmpeg process to every connected tab.
- A disconnected browser stops the child process after a short grace period.
- FFmpeg uses two worker threads and below-normal priority on Windows.
- The hard input limit is three tracks, even if an environment variable requests
  a larger value.

The default is intentionally two tracks:

```powershell
$env:DJ_MIX_WINDOW="2"
python -m pulse_deck
```

## FFmpeg discovery

`pulse_deck.ffmpeg_utils` first looks for `ffmpeg` on `PATH`. If none is found, it asks
`imageio-ffmpeg` for its bundled executable. Tempo matching uses FFmpeg's common
`atempo` filter rather than an optional external Rubber Band build.

## Library analysis

Analysis is optional and should be run while streaming is stopped:

```powershell
python -m pip install -e ".[analysis]"
python -m pulse_deck.scan_library --music downloads --db dj_features.db
```

The resulting database supplies BPM, beat positions, energy and Camelot key.
Without it, playback still works in shuffle mode.

## Troubleshooting

### Port 8080 is already in use

Use a different port:

```powershell
$env:DJ_PORT="8090"
python -m pulse_deck
```

Or identify the process that owns the default port:

```powershell
Get-NetTCPConnection -LocalPort 8080 -State Listen
```

### Files do not appear

Check that audio is inside a genre folder such as `downloads/DNB`. The library
list is cached for three seconds, so wait briefly or reload the panel after
adding files.

### High CPU use

Stop library analysis before starting the web player, keep `DJ_MIX_WINDOW=2`
and close unused tabs. Multiple tabs share one encoder, but each visualizer still
uses browser rendering time.

## Linux legacy path

Set `DJ_STREAM_MODE=jack` to use the older JACK capture endpoint. That route
requires a working JACK/SuperCollider setup and is maintained separately from
the default Windows file mixer.
