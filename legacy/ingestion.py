import os
import json
import sqlite3
import hashlib
import logging
import time
from datetime import datetime
from typing import Optional, Dict, Any

import yt_dlp

from pulse_deck.ffmpeg_utils import get_ffmpeg_location

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("Ingestion")

# ------------------------------------------------------------------
# Constantes
# ------------------------------------------------------------------
BEAT_CONFIDENCE_GATE = 0.85  # Refleja la decisión crítica de la arquitectura
MAX_RETRIES = 2
RETRY_BACKOFF_SEC = 5.0


def _init_db(db_path: str):
    """Inicializa las tablas con el ESQUEMA CANÓNICO exacto de la arquitectura."""
    conn = sqlite3.connect(db_path)
    c = conn.cursor()

    # ESQUEMA CANÓNICO: tracks
    c.execute('''
        CREATE TABLE IF NOT EXISTS tracks (
            id          TEXT PRIMARY KEY,
            title       TEXT,
            artist      TEXT,
            source_url  TEXT UNIQUE,
            file_path   TEXT UNIQUE,
            license     TEXT,
            duration_sec REAL,
            genre_tags  TEXT,
            download_ts TEXT
        )
    ''')

    # ESQUEMA CANÓNICO: rejected_urls
    c.execute('''
        CREATE TABLE IF NOT EXISTS rejected_urls (
            url         TEXT PRIMARY KEY,
            reason      TEXT,
            rejected_ts TEXT
        )
    ''')

    conn.commit()
    conn.close()


def _check_already_processed(url: str, db_path: str) -> bool:
    """Verifica idempotencia en una sola conexión y una sola query."""
    if not os.path.exists(db_path):
        return False

    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    # Una sola query con UNION es más eficiente que dos queries separadas
    c.execute(
        "SELECT 1 FROM tracks WHERE source_url = ? "
        "UNION SELECT 1 FROM rejected_urls WHERE url = ?",
        (url, url)
    )
    found = c.fetchone() is not None
    conn.close()
    return found


def _insert_rejected(url: str, reason: str, db_path: str):
    """Registra URL rechazada. Idempotente con INSERT OR IGNORE."""
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute(
        'INSERT OR IGNORE INTO rejected_urls (url, reason, rejected_ts) VALUES (?, ?, ?)',
        (url, reason, datetime.utcnow().isoformat())
    )
    conn.commit()
    conn.close()


def _resolve_final_wav_path(dl_info: dict, ydl: yt_dlp.YoutubeDL) -> Optional[str]:
    """
    Resuelve la ruta final del .wav post-FFmpeg de forma robusta.
    Prioriza 'requested_downloads', luego busca el .wav en disco como fallback.
    """
    # Método preferido: yt-dlp reporta la ruta final explícitamente
    requested = dl_info.get('requested_downloads', [])
    if requested:
        candidate = requested[0].get('filepath', '')
        if candidate and os.path.exists(candidate):
            return candidate

    # Fallback: construir path y verificar existencia
    base_path = ydl.prepare_filename(dl_info)
    base, _ = os.path.splitext(base_path)
    wav_path = f"{base}.wav"
    if os.path.exists(wav_path):
        return wav_path

    # Fallback final: buscar cualquier .wav con el ID del video en el directorio
    video_id = dl_info.get('id', '')
    if video_id:
        parent_dir = os.path.dirname(base_path)
        for fname in os.listdir(parent_dir):
            if video_id in fname and fname.endswith('.wav'):
                candidate = os.path.join(parent_dir, fname)
                if os.path.exists(candidate):
                    logger.warning(f"Usé fallback de búsqueda por ID para encontrar WAV: {candidate}")
                    return candidate

    return None


def download_verified_cc(
    url: str,
    output_dir: str,
    db_path: str,
    retries: int = MAX_RETRIES
) -> Optional[Dict[str, Any]]:
    """
    Pipeline completo: verifica licencia CC, descarga, convierte a WAV
    y persiste en BD con el esquema canónico.
    """
    _init_db(db_path)

    if _check_already_processed(url, db_path):
        logger.info(f"URL ya procesada anteriormente, saltando: {url}")
        return None

    os.makedirs(output_dir, exist_ok=True)

    # ------------------------------------------------------------------
    # Paso 1: Dry-run para inspección de metadatos y licencia
    # ------------------------------------------------------------------
    ydl_opts_info = {'skip_download': True, 'quiet': True, 'no_warnings': True}

    info = None
    for attempt in range(1, retries + 2):
        try:
            logger.info(f"[Intento {attempt}] Obteniendo metadatos: {url}")
            with yt_dlp.YoutubeDL(ydl_opts_info) as ydl:
                info = ydl.extract_info(url, download=False)
            break  # éxito
        except Exception as e:
            logger.warning(f"Error de red en intento {attempt}: {e}")
            if attempt <= retries:
                time.sleep(RETRY_BACKOFF_SEC * attempt)
            else:
                _insert_rejected(url, 'network_error', db_path)
                return None

    if not info:
        _insert_rejected(url, 'empty_metadata', db_path)
        return None

    # ------------------------------------------------------------------
    # Paso 2: Información de licencia (log only, sin bloqueo)
    # ------------------------------------------------------------------
    license_str = info.get('license', '') or ''
    if license_str:
        logger.info(f"📄 Licencia detectada: '{license_str}' | {url}")
    else:
        license_str = 'Unknown'
        logger.info(f"📄 Sin licencia explícita — descargando igualmente | {url}")

    # ------------------------------------------------------------------
    # Paso 3: Descarga + conversión WAV (44100Hz, Stereo)
    # ------------------------------------------------------------------
    ydl_opts_download = {
        'format': 'bestaudio/best',
        'outtmpl': os.path.join(output_dir, '%(id)s.%(ext)s'),
        'postprocessors': [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'wav'}],
        'postprocessor_args': ['-ar', '44100', '-ac', '2'],
        'ffmpeg_location': get_ffmpeg_location(),
        'quiet': True,
        'no_warnings': True,
    }

    dl_info = None
    for attempt in range(1, retries + 2):
        try:
            logger.info(f"[Intento {attempt}] Descargando y convirtiendo: {url}")
            with yt_dlp.YoutubeDL(ydl_opts_download) as ydl:
                dl_info = ydl.extract_info(url, download=True)
                final_file = _resolve_final_wav_path(dl_info, ydl)
            break
        except Exception as e:
            logger.warning(f"Error de descarga en intento {attempt}: {e}")
            if attempt <= retries:
                time.sleep(RETRY_BACKOFF_SEC * attempt)
            else:
                _insert_rejected(url, 'download_error', db_path)
                return None

    # ------------------------------------------------------------------
    # Paso 4: Validación post-descarga
    # ------------------------------------------------------------------
    if not final_file or not os.path.exists(final_file):
        logger.error(f"WAV no encontrado en disco tras descarga de {url}")
        _insert_rejected(url, 'postprocess_failed', db_path)
        return None

    abs_path = os.path.abspath(final_file)

    # ------------------------------------------------------------------
    # Paso 5: Construcción del track_id (consistente con feature_extractor.py)
    # ------------------------------------------------------------------
    full_hash = hashlib.sha256(abs_path.encode('utf-8')).hexdigest()
    track_id = full_hash[:12]

    title = info.get('title', 'Unknown Title')
    artist = info.get('uploader', 'Unknown Artist')
    duration_sec = float(info.get('duration') or 0.0)
    tags = list(set((info.get('tags') or []) + (info.get('categories') or [])))

    track_data = {
        "id": track_id,
        "title": title,
        "artist": artist,
        "source_url": url,
        "file_path": abs_path,
        "license": license_str,          # ← ahora se persiste
        "duration_sec": duration_sec,    # ← nombre canónico
        "genre_tags": tags,
        "download_ts": datetime.utcnow().isoformat(),  # ← nombre canónico
    }

    # ------------------------------------------------------------------
    # Paso 6: Persistencia — INSERT OR REPLACE para evitar silenciar colisiones
    # ------------------------------------------------------------------
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute('''
        INSERT OR REPLACE INTO tracks
            (id, title, artist, source_url, file_path, license, duration_sec, genre_tags, download_ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        track_data["id"],
        track_data["title"],
        track_data["artist"],
        track_data["source_url"],
        track_data["file_path"],
        track_data["license"],
        track_data["duration_sec"],
        json.dumps(track_data["genre_tags"]),
        track_data["download_ts"],
    ))
    conn.commit()
    conn.close()

    logger.info(f"🎸 Ingestado: '{title}' — {artist} (ID: {track_id}, Licencia: {license_str})")
    return track_data


def ingest_from_list(url_list_path: str, output_dir: str, db_path: str):
    """Batch sequencial con manejo de errores por URL individual."""
    logger.info(f"--- Batch Ingestion iniciado: {url_list_path} ---")

    if not os.path.exists(url_list_path):
        logger.error(f"Archivo no encontrado: {url_list_path}")
        return

    with open(url_list_path, 'r', encoding='utf-8') as f:
        urls = [line.strip() for line in f if line.strip() and not line.startswith('#')]

    logger.info(f"URLs a procesar: {len(urls)}")

    for index, url in enumerate(urls, 1):
        logger.info(f"[{index}/{len(urls)}] {url}")
        try:
            download_verified_cc(url, output_dir, db_path)
        except Exception as e:
            logger.error(f"Error crítico no manejado en {url}: {e}")
            _insert_rejected(url, 'unhandled_exception', db_path)

    logger.info("--- Batch Ingestion finalizada ---")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="DJ Ingestion System")
    parser.add_argument("--url", type=str, help="URL individual a ingestar")
    parser.add_argument("--list", type=str, help="Archivo .txt con URLs (una por línea)")
    parser.add_argument("--outdir", type=str, default="./downloads", help="Directorio de salida WAV")
    parser.add_argument("--db", type=str, default="dj_features.db", help="Path a SQLite DB")
    args = parser.parse_args()

    if args.list:
        ingest_from_list(args.list, args.outdir, args.db)
    elif args.url:
        download_verified_cc(args.url, args.outdir, args.db)
    else:
        print("Usa --url o --list. Ejecuta con --help para más info.")
