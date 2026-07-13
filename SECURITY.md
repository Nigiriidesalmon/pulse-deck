# Security

Pulse Deck is a local experimental application and has no authentication.

- The default host is `127.0.0.1`, which keeps the panel on the local machine.
- Setting `DJ_HOST=0.0.0.0` exposes the interface and audio endpoint to the local
  network. Do this only on a trusted network.
- Never commit `.env` files, Spotify credentials, local audio, playlist URLs or
  generated databases.

For a security issue, avoid posting secrets or private media in a public issue.
Contact the repository owner privately with reproduction steps and impact.
