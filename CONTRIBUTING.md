# Contributing

Pulse Deck is intentionally small. Contributions should improve reliability,
audio quality, portability or clarity without turning the default installation
into a large research stack.

## Before opening a change

1. Do not commit music, generated databases, playlist URLs or credentials.
2. Keep FFmpeg input and worker limits intact unless measurements justify a
   safe change.
3. Add focused tests for planner, streaming or resource-management behavior.
4. Run the lightweight suite:

```powershell
python -m unittest -q test_mix_engine.py test_shared_stream.py test_web_stream.py
python -m compileall -q web_stream.py mix_engine.py shared_stream.py
```

Describe what changed, how it was tested and whether it affects CPU or memory
use. Audio samples used for manual testing must be owned or appropriately
licensed and must not be committed.
