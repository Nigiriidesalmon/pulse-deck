import argparse
import base64
import csv
import json
import os
import re
from pathlib import Path
from typing import Dict, Iterable, List

import requests


GENRE_ALIASES = {
    "dnb": "DNB",
    "drum and bass": "DNB",
    "drum & bass": "DNB",
    "jungle": "DNB",
    "liquid funk": "DNB",
    "jump up": "DNB",
    "neurofunk": "DNB",
    "house": "HOUSE",
    "tech house": "HOUSE",
    "deep house": "HOUSE",
    "progressive house": "HOUSE",
    "techno": "TECHNO",
    "minimal techno": "TECHNO",
    "melodic techno": "TECHNO",
    "trap": "TRAP",
    "hip hop": "HIPHOP",
    "rap": "HIPHOP",
    "reggaeton": "REGGAETON",
    "latin": "LATIN",
    "afrobeats": "AFROBEATS",
    "dancehall": "DANCEHALL",
    "pop": "POP",
}


def _playlist_id(value: str) -> str:
    match = re.search(r"playlist/([A-Za-z0-9]+)", value)
    if match:
        return match.group(1)
    return value.strip()


def _token(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    headers = {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}
    data = {"grant_type": "client_credentials"}
    response = requests.post("https://accounts.spotify.com/api/token", headers=headers, data=data, timeout=30)
    response.raise_for_status()
    return response.json()["access_token"]


def _get_json(url: str, token: str, params: Dict = None) -> Dict:
    response = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params or {}, timeout=30)
    response.raise_for_status()
    return response.json()


def _chunks(values: List[str], size: int) -> Iterable[List[str]]:
    for index in range(0, len(values), size):
        yield values[index:index + size]


def _bucket_genre(genres: List[str]) -> str:
    lowered = [genre.lower() for genre in genres]
    for genre in lowered:
        for needle, folder in GENRE_ALIASES.items():
            if needle in genre:
                return folder
    return "OTHER"


def fetch_playlist(playlist_url_or_id: str, client_id: str, client_secret: str) -> Dict:
    token = _token(client_id, client_secret)
    playlist_id = _playlist_id(playlist_url_or_id)
    playlist = _get_json(f"https://api.spotify.com/v1/playlists/{playlist_id}", token)

    tracks = []
    artist_ids = set()
    page = playlist["tracks"]
    while page:
        for item in page.get("items", []):
            track = item.get("track")
            if not track:
                continue
            artists = track.get("artists", [])
            for artist in artists:
                if artist.get("id"):
                    artist_ids.add(artist["id"])
            tracks.append(
                {
                    "spotify_id": track.get("id"),
                    "title": track.get("name", ""),
                    "artists": [artist.get("name", "") for artist in artists],
                    "artist_ids": [artist.get("id") for artist in artists if artist.get("id")],
                    "album": (track.get("album") or {}).get("name", ""),
                    "duration_ms": track.get("duration_ms", 0),
                    "external_url": (track.get("external_urls") or {}).get("spotify", ""),
                }
            )

        next_url = page.get("next")
        page = _get_json(next_url, token) if next_url else None

    artist_genres = {}
    for ids in _chunks(sorted(artist_ids), 50):
        data = _get_json("https://api.spotify.com/v1/artists", token, params={"ids": ",".join(ids)})
        for artist in data.get("artists", []):
            artist_genres[artist["id"]] = artist.get("genres", [])

    for track in tracks:
        genres = []
        for artist_id in track["artist_ids"]:
            genres.extend(artist_genres.get(artist_id, []))
        track["genres"] = sorted(set(genres))
        track["folder"] = _bucket_genre(track["genres"])

    return {
        "playlist": {
            "id": playlist_id,
            "name": playlist.get("name", ""),
            "owner": (playlist.get("owner") or {}).get("display_name", ""),
            "external_url": (playlist.get("external_urls") or {}).get("spotify", ""),
        },
        "tracks": tracks,
    }


def write_outputs(payload: Dict, output_dir: str):
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    folders = sorted({track["folder"] for track in payload["tracks"]})
    for folder in folders:
        (out / folder).mkdir(exist_ok=True)

    with (out / "spotify_playlist_manifest.json").open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=4, ensure_ascii=False)

    with (out / "spotify_playlist_manifest.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["folder", "title", "artists", "album", "duration_ms", "genres", "external_url"],
        )
        writer.writeheader()
        for track in payload["tracks"]:
            writer.writerow(
                {
                    "folder": track["folder"],
                    "title": track["title"],
                    "artists": ", ".join(track["artists"]),
                    "album": track["album"],
                    "duration_ms": track["duration_ms"],
                    "genres": ", ".join(track["genres"]),
                    "external_url": track["external_url"],
                }
            )


def main():
    parser = argparse.ArgumentParser(description="Importa metadata de una playlist de Spotify y crea carpetas por genero.")
    parser.add_argument("playlist", help="URL o ID de playlist de Spotify")
    parser.add_argument("--out", default="downloads", help="Carpeta base donde crear generos y manifests")
    parser.add_argument("--client-id", default=os.environ.get("SPOTIFY_CLIENT_ID"))
    parser.add_argument("--client-secret", default=os.environ.get("SPOTIFY_CLIENT_SECRET"))
    args = parser.parse_args()

    if not args.client_id or not args.client_secret:
        parser.error("Configura SPOTIFY_CLIENT_ID y SPOTIFY_CLIENT_SECRET, o pasa --client-id/--client-secret.")

    payload = fetch_playlist(args.playlist, args.client_id, args.client_secret)
    write_outputs(payload, args.out)
    print(f"Importados {len(payload['tracks'])} tracks en {args.out}")


if __name__ == "__main__":
    main()
