import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

import librosa

from .feature_extractor import extract_features


logger = logging.getLogger("LibraryScanner")

AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg"}


def _init_db(db_path: str):
    with sqlite3.connect(db_path) as conn:
        c = conn.cursor()
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS tracks (
                id TEXT PRIMARY KEY,
                title TEXT,
                artist TEXT,
                source_url TEXT UNIQUE,
                file_path TEXT UNIQUE,
                license TEXT,
                duration_sec REAL,
                genre_tags TEXT,
                download_ts TEXT
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS rejected_urls (
                url TEXT PRIMARY KEY,
                reason TEXT,
                rejected_ts TEXT
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS features (
                track_id TEXT PRIMARY KEY,
                bpm REAL,
                bpm_confidence REAL,
                beat_times_json TEXT,
                musical_key TEXT,
                camelot_key TEXT,
                avg_rms_energy REAL,
                spectral_embedding TEXT,
                auto_mix_eligible INTEGER,
                requires_manual_review INTEGER,
                analyzed_ts TEXT
            )
            """
        )


def _track_id(file_path: str) -> str:
    abs_path = os.path.abspath(file_path)
    return hashlib.sha256(abs_path.encode("utf-8")).hexdigest()[:12]


def _title_artist_from_path(path: Path) -> Tuple[str, str]:
    fallback_title = re.sub(r"^\d+\.\s*", "", path.stem).strip() or path.stem
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path), easy=True)
        if audio:
            title_values = audio.get("title") or []
            artist_values = audio.get("artist") or audio.get("albumartist") or []
            title = str(title_values[0]).strip() if title_values else fallback_title
            artist = str(artist_values[0]).strip() if artist_values else "Unknown Artist"
            return title or fallback_title, artist or "Unknown Artist"
    except Exception as exc:
        logger.debug("No se pudieron leer tags de %s: %s", path, exc)

    return fallback_title, "Unknown Artist"


def _genre_tags(path: Path, root: Path) -> List[str]:
    try:
        rel = path.relative_to(root)
        first_folder = rel.parts[0] if len(rel.parts) > 1 else "ALL"
    except ValueError:
        first_folder = "ALL"

    tags = {first_folder, first_folder.lower(), first_folder.upper()}
    normalized = first_folder.replace("_", " ").replace("-", " ")
    tags.add(normalized)
    if normalized.lower() in {"dnb", "drum and bass", "drum & bass"}:
        tags.update(["DNB", "Drum and Bass", "drum and bass"])
    return sorted(tags)


def _audio_files(root: str) -> Iterable[Path]:
    base = Path(root)
    for path in base.rglob("*"):
        if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS:
            yield path


def _already_analyzed(db_path: str, track_id: str) -> bool:
    if not os.path.exists(db_path):
        return False
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT 1 FROM features WHERE track_id = ?", (track_id,)).fetchone()
    return row is not None


def _upsert_track_metadata(
    db_path: str,
    track_id: str,
    file_path: str,
    title: str,
    artist: str,
    duration_sec: float,
    tags: List[str],
):
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO tracks
                (id, title, artist, source_url, file_path, license, duration_sec, genre_tags, download_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                artist = excluded.artist,
                file_path = excluded.file_path,
                duration_sec = excluded.duration_sec,
                genre_tags = excluded.genre_tags
            """,
            (
                track_id,
                title,
                artist,
                None,
                file_path,
                "Local",
                duration_sec,
                json.dumps(tags),
                datetime.now(UTC).isoformat(),
            ),
        )


def _prune_missing_tracks(db_path: str) -> int:
    removed = 0
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT id, file_path FROM tracks").fetchall()
        missing_ids = [track_id for track_id, file_path in rows if not file_path or not os.path.exists(file_path)]
        for track_id in missing_ids:
            conn.execute("DELETE FROM features WHERE track_id = ?", (track_id,))
            conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        removed = len(missing_ids)
    return removed


def _duration(path: Path) -> float:
    try:
        return float(librosa.get_duration(path=str(path)))
    except Exception:
        return 0.0


def scan_library(
    music_dir: str,
    db_path: str,
    force: bool = False,
    strict_eligibility: bool = False,
    limit: int = 0,
    prune_missing: bool = True,
) -> Dict[str, int]:
    root = Path(music_dir).resolve()
    _init_db(db_path)

    files = list(_audio_files(str(root)))
    if limit > 0:
        files = files[:limit]

    stats = {"found": len(files), "analyzed": 0, "refreshed": 0, "skipped": 0, "failed": 0, "pruned": 0}
    if prune_missing:
        stats["pruned"] = _prune_missing_tracks(db_path)
        if stats["pruned"]:
            logger.info("Eliminados %s registros con archivos inexistentes", stats["pruned"])
    logger.info("Encontrados %s archivos de audio en %s", len(files), root)

    for index, path in enumerate(files, 1):
        abs_path = str(path.resolve())
        tid = _track_id(abs_path)

        title, artist = _title_artist_from_path(path)
        tags = _genre_tags(path.resolve(), root)
        duration_sec = _duration(path)

        if not force and _already_analyzed(db_path, tid):
            stats["skipped"] += 1
            _upsert_track_metadata(db_path, tid, abs_path, title, artist, duration_sec, tags)
            stats["refreshed"] += 1
            logger.info("[%s/%s] Features existentes, metadata refrescada: %s", index, len(files), path.name)
            continue

        logger.info("[%s/%s] Analizando: %s", index, len(files), path.name)
        try:
            features = extract_features(abs_path)
            relaxed_eligible = features.get("bpm", 0.0) > 0.0 and len(features.get("spectral_embedding", [])) == 512
            auto_mix_eligible = features["auto_mix_eligible"] if strict_eligibility else relaxed_eligible
            analyzed_ts = datetime.now(UTC).isoformat()

            with sqlite3.connect(db_path) as conn:
                c = conn.cursor()
                c.execute(
                    """
                    INSERT OR REPLACE INTO tracks
                        (id, title, artist, source_url, file_path, license, duration_sec, genre_tags, download_ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        title,
                        artist,
                        None,
                        abs_path,
                        "Local",
                        duration_sec,
                        json.dumps(tags),
                        analyzed_ts,
                    ),
                )
                c.execute(
                    """
                    INSERT OR REPLACE INTO features (
                        track_id, bpm, bpm_confidence, beat_times_json,
                        musical_key, camelot_key, avg_rms_energy,
                        spectral_embedding, auto_mix_eligible, requires_manual_review,
                        analyzed_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        features["bpm"],
                        features["bpm_confidence"],
                        json.dumps(features["beat_times"]),
                        features["musical_key"],
                        features["camelot_key"],
                        features["avg_rms_energy"],
                        json.dumps(features["spectral_embedding"]),
                        1 if auto_mix_eligible else 0,
                        0 if auto_mix_eligible else 1,
                        analyzed_ts,
                    ),
                )

            stats["analyzed"] += 1
        except Exception as exc:
            stats["failed"] += 1
            logger.exception("Fallo analizando %s: %s", path, exc)

    return stats


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    parser = argparse.ArgumentParser(description="Analiza la biblioteca local por carpetas y rellena dj_features.db.")
    parser.add_argument("--music", default="downloads", help="Carpeta raiz de musica")
    parser.add_argument("--db", default="dj_features.db", help="SQLite de salida")
    parser.add_argument("--force", action="store_true", help="Reanaliza aunque ya existan features")
    parser.add_argument("--strict-eligibility", action="store_true", help="Usa el gate estricto de beat confidence")
    parser.add_argument("--limit", type=int, default=0, help="Limita numero de archivos para pruebas")
    parser.add_argument("--keep-missing", action="store_true", help="No elimina registros cuyos archivos ya no existen")
    args = parser.parse_args()

    stats = scan_library(
        music_dir=args.music,
        db_path=args.db,
        force=args.force,
        strict_eligibility=args.strict_eligibility,
        limit=args.limit,
        prune_missing=not args.keep_missing,
    )
    logger.info("Resultado: %s", stats)


if __name__ == "__main__":
    main()
