import os
import argparse
import logging
from pulse_deck.feature_extractor import batch_process

from .ingestion import ingest_from_list
from .mood_engine import generate_set_plan

logging.basicConfig(level=logging.INFO, format='%(asctime)s - Bootstrap - %(levelname)s - %(message)s')
logger = logging.getLogger()

def setup_pipeline(urls_file: str, db_path: str, downloads_dir: str):
    logger.info("🚀 INICIANDO BOOTSTRAP DEL DJ AUTÓNOMO 🚀")
    
    # 1. INGESTIÓN
    logger.info("\n--- PASO 1: INGESTIÓN DE AUDIO ---")
    if not os.path.exists(urls_file):
        logger.error(f"No se encontró el archivo de URLs: {urls_file}")
        return
    ingest_from_list(urls_file, downloads_dir, db_path)
    
    # 2. FEATURE EXTRACTION
    logger.info("\n--- PASO 2: EXTRACCIÓN DE FEATURES (IA) ---")
    batch_process(downloads_dir, db_path)
    
    # 3. MOOD ENGINE (PLANIFICACIÓN)
    logger.info("\n--- PASO 3: GENERACIÓN DEL PLAN DEL SET ---")
    plan_path = "set_plan.json"
    generate_set_plan(
        genres=[
            "Hip Hop", "Trap", "Reggaeton", "Afrobeats", "Dancehall",
            "House", "Deep House", "Tech House", "Progressive House",
            "Techno", "Minimal Techno", "Melodic Techno", "Breakbeat",
            "Drum and Bass", "UK Garage", "Latin", "Pop", "R&B"
        ],
        age_range=(20, 35),
        venue_vibe="Club Underground",
        output_path=plan_path
    )
    
    logger.info("\n✅ BOOTSTRAP COMPLETADO.")
    logger.info("Para iniciar el set, ejecuta:")
    logger.info("1. Abre otra terminal y arranca SuperCollider: sclang audio_server.scd")
    logger.info(f"2. Ejecuta el orquestador: python main.py --db {db_path} --plan {plan_path} --duration 60")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Prepara el entorno, descarga y analiza datos.")
    parser.add_argument("--urls", type=str, default="urls.txt", help="Archivo txt con URLs de YouTube")
    parser.add_argument("--db", type=str, default="dj_features.db", help="Ruta de la DB SQLite")
    parser.add_argument("--dir", type=str, default="./downloads", help="Carpeta para los WAVs")
    args = parser.parse_args()
    
    setup_pipeline(args.urls, args.db, args.dir)
