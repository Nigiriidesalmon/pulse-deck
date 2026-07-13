import os
import glob
import json
import sqlite3
import hashlib
import logging
import concurrent.futures
from datetime import datetime
from typing import Dict, Any

import numpy as np
import librosa
# openl3 eliminado: incompatible con Python 3.13 (usa módulo 'imp' deprecado).
# Se reemplaza por embeddings espectrales compuestos via librosa (MFCC + chroma + spectral_contrast).
# El vector resultante es de 512 dimensiones para compatibilidad con el índice FAISS.

# Configuración de Logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("FeatureExtractor")

# Diccionario estático para la Rueda de Camelot (Camelot Wheel)
CAMELOT_WHEEL = {
    "B major": "1B", "G# minor": "1A", "Ab minor": "1A",
    "F# major": "2B", "Gb major": "2B", "D# minor": "2A", "Eb minor": "2A",
    "Db major": "3B", "C# major": "3B", "Bb minor": "3A", "A# minor": "3A",
    "Ab major": "4B", "G# major": "4B", "F minor": "4A",
    "Eb major": "5B", "D# major": "5B", "C minor": "5A",
    "Bb major": "6B", "A# major": "6B", "G minor": "6A",
    "F major": "7B", "D minor": "7A",
    "C major": "8B", "A minor": "8A",
    "G major": "9B", "E minor": "9A",
    "D major": "10B", "B minor": "10A",
    "A major": "11B", "F# minor": "11A", "Gb minor": "11A",
    "E major": "12B", "C# minor": "12A", "Db minor": "12A"
}

def get_key_and_scale(y: np.ndarray, sr: int) -> str:
    """
    Extrae la nota raíz y la escala (mayor/menor) usando un cromagrama.
    Implementación basada en el algoritmo de Krumhansl-Schmuckler.
    """
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
    chroma_vals = np.sum(chroma, axis=1)
    pitches = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
    
    major_profile = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
    minor_profile = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
    
    best_corr = -1
    best_key = "Unknown"
    
    for i in range(12):
        rotated_major = np.roll(major_profile, i)
        rotated_minor = np.roll(minor_profile, i)
        
        corr_major = np.corrcoef(chroma_vals, rotated_major)[0, 1]
        corr_minor = np.corrcoef(chroma_vals, rotated_minor)[0, 1]
        
        if corr_major > best_corr:
            best_corr = corr_major
            best_key = f"{pitches[i]} major"
            
        if corr_minor > best_corr:
            best_corr = corr_minor
            best_key = f"{pitches[i]} minor"
            
    return best_key

def extract_features(file_path: str) -> Dict[str, Any]:
    """
    Función principal de análisis para una pista de audio.
    """
    logger.info(f"Extracting features for {file_path}")
    
    # 1. Audio loading: limitamos a los primeros 300 segundos
    y, sr = librosa.load(file_path, duration=300.0)
    
    # 2. BPM & Beats
    bpm_librosa, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
    if isinstance(bpm_librosa, np.ndarray):
        bpm_librosa = bpm_librosa[0]
        
    beat_times = librosa.frames_to_time(beat_frames, sr=sr)
    
    # 3. Cálculo Crítico de Confianza
    if len(beat_times) > 1:
        intervals = np.diff(beat_times)
        mean_int = np.mean(intervals)
        if mean_int > 0:
            raw_confidence = 1.0 - (np.std(intervals) / mean_int)
        else:
            raw_confidence = 0.0
        
        bpm_confidence = max(0.0, min(1.0, float(raw_confidence)))
        calculated_bpm = 60.0 / np.median(intervals)
    else:
        bpm_confidence = 0.0
        calculated_bpm = 0.0
        
    # 4. Gatekeeper Lógico
    auto_mix_eligible = False
    if bpm_confidence > 0.85 and abs(bpm_librosa - calculated_bpm) < 1.0:
        auto_mix_eligible = True
        
    # 5. Tonalidad y Camelot Wheel
    musical_key = get_key_and_scale(y, sr)
    camelot_key = CAMELOT_WHEEL.get(musical_key, "Unknown")
    if camelot_key == "Unknown":
        logger.warning(f"Key '{musical_key}' not found in Camelot Wheel dictionary.")
    
    # 6. Energía (RMS promedio, normalizado limitándolo a [0, 1])
    rms = librosa.feature.rms(y=y)[0]
    avg_rms_energy = float(np.clip(np.mean(rms), 0.0, 1.0))
    
    # 7. Embeddings Espectrales (Sustituto de OpenL3)
    # Composición de features de librosa para generar un vector de 512 dimensiones.
    # - MFCCs (40 coefs × 10 stats = 400 dims): capturan timbre y textura.
    # - Chroma (12 × 4 stats = 48 dims): información tonal.
    # - Spectral Contrast (7 × 4 stats = 28 dims): diferencia de picos/valles espectrales.
    # - Zero-pad final hasta 512 dims exactos.
    
    def _compute_stats(feat_matrix):
        """Extrae mean, std, min, max por coeficiente. Retorna vector 1D."""
        stats = []
        for func in [np.mean, np.std, np.min, np.max]:
            stats.append(func(feat_matrix, axis=1))
        return np.concatenate(stats)
    
    # MFCCs: 40 coeficientes × 4 stats = 160 dims
    mfcc = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=40)
    mfcc_stats = _compute_stats(mfcc)  # (160,)
    
    # MFCCs delta + delta2: 40×4 + 40×4 = 320 dims más
    mfcc_delta = librosa.feature.delta(mfcc)
    mfcc_delta2 = librosa.feature.delta(mfcc, order=2)
    mfcc_d_stats = _compute_stats(mfcc_delta)    # (160,)
    mfcc_d2_stats = _compute_stats(mfcc_delta2)  # (160,)
    
    # Chroma: 12 × 4 = 48 dims
    chroma_feat = librosa.feature.chroma_cqt(y=y, sr=sr)
    chroma_stats = _compute_stats(chroma_feat)  # (48,)
    
    # Spectral Contrast: 7 × 4 = 28 dims
    contrast = librosa.feature.spectral_contrast(y=y, sr=sr)
    contrast_stats = _compute_stats(contrast)  # (28,)
    
    # Total: 160 + 160 + 160 + 48 + 28 = 556 dims → truncar a 512
    raw_embedding = np.concatenate([mfcc_stats, mfcc_d_stats, mfcc_d2_stats, chroma_stats, contrast_stats])
    spectral_embedding = raw_embedding[:512].astype(np.float32)
        
    return {
        "bpm": float(calculated_bpm) if calculated_bpm > 0.0 else float(bpm_librosa),
        "bpm_confidence": bpm_confidence,
        "beat_times": beat_times.tolist(),
        "musical_key": musical_key,
        "camelot_key": camelot_key,
        "avg_rms_energy": avg_rms_energy,
        "spectral_embedding": spectral_embedding.tolist(),
        "auto_mix_eligible": auto_mix_eligible
    }

def _init_db(db_path: str):
    """Inicializa la tabla features en SQLite con el esquema estricto."""
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute('''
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
    ''')
    conn.commit()
    conn.close()

def _process_single_file(file_path: str) -> Dict[str, Any]:
    """Wrapper para ejecutar extract_features y añadir metadatos en un proceso separado."""
    # FIX: Normalizar a path absoluto ANTES de hashear para garantizar consistencia
    # con ingestion.py, que usa os.path.abspath(). Sin esto, glob puede devolver
    # paths relativos cuyo SHA256 difiere y el JOIN de SQLite falla silenciosamente.
    file_path = os.path.abspath(file_path)
    
    features = extract_features(file_path)
    
    # Track ID: Primeros 12 caracteres del SHA256 del path absoluto.
    # LIMITACIÓN CONOCIDA: Si el archivo se renombra o mueve, el ID cambiará.
    # Para producción, se debería hashear los primeros N segundos del contenido del audio.
    full_hash = hashlib.sha256(file_path.encode('utf-8')).hexdigest()
    track_id = full_hash[:12]
    
    features["track_id"] = track_id
    features["file_path"] = file_path
    return features

def batch_process(directory: str, db_path: str):
    """
    Itera sobre archivos .wav y procesa sus características en paralelo.
    """
    _init_db(db_path)
    
    # Buscar todos los archivos .wav recursivamente
    search_pattern = os.path.join(directory, "**", "*.wav")
    wav_files = glob.glob(search_pattern, recursive=True)
    
    logger.info(f"Found {len(wav_files)} WAV files in '{directory}'")
    
    results = []
    
    # Procesar en paralelo limitando workers para no saturar memoria RAM con análisis de audio
    MAX_WORKERS = max(1, min(2, os.cpu_count() or 1))
    with concurrent.futures.ProcessPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_file = {executor.submit(_process_single_file, f): f for f in wav_files}
        
        for future in concurrent.futures.as_completed(future_to_file):
            file_path = future_to_file[future]
            try:
                # Timeout crítico de 120 segundos
                data = future.result(timeout=120.0)
                results.append(data)
                logger.info(f"Successfully processed {file_path}")
                
            except concurrent.futures.TimeoutError:
                logger.warning(f"Timeout processing {file_path} (exceeded 120s). Skipping.")
            except Exception as e:
                logger.warning(f"Error processing {file_path}: {e}. Skipping.")
                
    # Escribir resultados a la base de datos
    if results:
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        
        for res in results:
            auto_mix_eligible = 1 if res["auto_mix_eligible"] else 0
            requires_manual_review = 1 if not res["auto_mix_eligible"] else 0
            
            c.execute('''
                INSERT OR REPLACE INTO features (
                    track_id, bpm, bpm_confidence, beat_times_json,
                    musical_key, camelot_key, avg_rms_energy,
                    spectral_embedding, auto_mix_eligible, requires_manual_review,
                    analyzed_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                res["track_id"],
                res["bpm"],
                res["bpm_confidence"],
                json.dumps(res["beat_times"]),
                res["musical_key"],
                res["camelot_key"],
                res["avg_rms_energy"],
                json.dumps(res["spectral_embedding"]),
                auto_mix_eligible,
                requires_manual_review,
                datetime.utcnow().isoformat()
            ))
        
        conn.commit()
        conn.close()
        logger.info(f"Inserted/Updated {len(results)} tracks in database '{db_path}'.")

if __name__ == "__main__":
    # Ejemplo de uso
    import argparse
    parser = argparse.ArgumentParser(description="DJ Feature Extractor")
    parser.add_argument("--dir", type=str, default="./", help="Directory with WAV files")
    parser.add_argument("--db", type=str, default="dj_features.db", help="Path to SQLite DB")
    args = parser.parse_args()
    
    batch_process(args.dir, args.db)
