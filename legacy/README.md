# Legacy research prototype

This directory preserves the original SuperCollider, OSC, FAISS and LLM
prototype. It is not required to run the current Pulse Deck web player and is
not covered by the lightweight test suite.

Install its optional dependencies only when studying this path:

```powershell
python -m pip install -e ".[analysis]"
python -m pip install -r legacy/requirements.txt
```

The code remains experimental. In particular, it may require SuperCollider,
JACK or API credentials and should not be treated as the supported Windows
runtime.
