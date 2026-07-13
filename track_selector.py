import sqlite3
import numpy as np
import faiss
import json
import logging
from typing import List, Dict, Any, Optional

# Configuración del logger
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("TrackSelector")


class TrackSelector:
    """
    Motor de Recomendación Musical Local para el DJ Autónomo.
    Usa Faiss para similitud semántica y un algoritmo multi-criterio para scoring.
    """
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.tracks = {}
        self.index_to_id = []
        self.index = None
        
        self._load_data()
        
    def _load_data(self):
        """
        Conecta a la BD y carga TODAS las pistas auto_mix_eligible en memoria.
        Inicializa el índice Faiss con los spectral_embeddings.
        """
        logger.info(f"Conectando a la base de datos '{self.db_path}' para cargar el catálogo...")
        try:
            with sqlite3.connect(self.db_path) as conn:
                c = conn.cursor()
                
                # JOIN entre tracks y features, filtrando solo las elegibles
                c.execute('''
                    SELECT t.id, t.title, t.artist, t.file_path, t.genre_tags,
                           f.bpm, f.camelot_key, f.avg_rms_energy, f.spectral_embedding
                    FROM tracks t
                    JOIN features f ON t.id = f.track_id
                    WHERE f.auto_mix_eligible = 1
                ''')
                rows = c.fetchall()
            
            if not rows:
                logger.warning("No se encontraron pistas elegibles (auto_mix_eligible=1) en la base de datos.")
                return
                
            embeddings = []
            
            for row in rows:
                tid, title, artist, file_path, genre_tags_json, bpm, camelot_key, energy, emb_json = row
                
                try:
                    emb = json.loads(emb_json)
                    genre_tags = json.loads(genre_tags_json) if genre_tags_json else []
                except Exception as e:
                    logger.warning(f"Fallo al parsear JSON para el track {tid}: {e}")
                    continue
                    
                self.tracks[tid] = {
                    'id': tid,
                    'title': title,
                    'artist': artist,
                    'file_path': file_path,
                    'genre_tags': list(genre_tags),
                    'bpm': float(bpm),
                    'camelot_key': camelot_key,
                    'energy': float(energy),
                    'embedding': np.array(emb, dtype=np.float32)
                }
                
                embeddings.append(self.tracks[tid]['embedding'])
                self.index_to_id.append(tid)
                
            # Inicializar FAISS (IndexFlatIP con normalización L2 para similitud coseno)
            emb_matrix = np.array(embeddings, dtype=np.float32)
            if emb_matrix.shape[0] > 0:
                dim = emb_matrix.shape[1]  # 512, según esquema canónico Phase 2
                faiss.normalize_L2(emb_matrix)
                self.index = faiss.IndexFlatIP(dim)
                self.index.add(emb_matrix)
                logger.info(f"FAISS (IndexFlatIP) inicializado con {len(self.tracks)} pistas (Dimensión del embedding: {dim}).")
                
        except Exception as e:
            logger.error(f"Error crítico cargando datos de SQLite: {e}")

    def _fuzzy_genre_match(self, track_genres: List[str], target_genres: set) -> bool:
        """
        Fuzzy matching de géneros: compara con case-insensitive substring matching.
        
        Resuelve la discrepancia entre genre_tags de YouTube (e.g. "Electronic music", "Music")
        y allowed_genres del LLM (e.g. "Tech House", "Minimal"). Con intersección exacta
        el match rate es ~0%. Con fuzzy substring se capturan relaciones como:
          - "Electronic music" contiene "electronic" → match con "Electronic"
          - "Tech House" contiene "house" → match con "House"
          - "Music" es genérico → match fácil con cualquier subgénero que lo contenga
        """
        for tg in target_genres:
            tg_lower = tg.lower()
            for genre in track_genres:
                genre_lower = genre.lower()
                # Bidireccional: "electronic" in "electronic music" OR "electronic music" in "electronic"
                if tg_lower in genre_lower or genre_lower in tg_lower:
                    return True
        return False

    def _camelot_score(self, key1: str, key2: str) -> float:
        """
        Matriz heurística de la Rueda de Camelot.
        Retorna:
          1.0 -> Misma Key
          0.8 -> Adyacente (Relative mayor/menor o número adyacente)
          0.0 -> Disonante
        """
        if not key1 or not key2 or key1 == "Unknown" or key2 == "Unknown":
            return 0.0
        if key1 == key2:
            return 1.0
        
        try:
            # Parsear "8A" -> 8, "A"
            n1, l1 = int(key1[:-1]), key1[-1]
            n2, l2 = int(key2[:-1]), key2[-1]
            
            # Mismo número, distinta letra (ej. 8A y 8B -> Relative minor/major)
            if n1 == n2 and l1 != l2:
                return 0.8
                
            # Misma letra, número adyacente (ej. 8A y 9A, o 12A y 1A)
            diff = abs(n1 - n2)
            if l1 == l2 and (diff == 1 or diff == 11):
                return 0.8
        except Exception:
            pass # Si el formato es inesperado, penaliza.
            
        return 0.0

    def select_next(
        self, 
        target_state: Dict[str, Any], 
        current_track_id: Optional[str], 
        play_history: List[str], 
        top_k: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Selecciona las mejores N pistas candidatas usando filtrado y scoring híbrido.
        """
        if not self.tracks:
            logger.warning("Catálogo vacío. Imposible recomendar.")
            return []
            
        # ---------------------------------------------------------
        # Paso 1: Filtrado Duro (Hard Filtering)
        # ---------------------------------------------------------
        target_genres = set(target_state.get('allowed_genres') or [])
        pref = target_state.get('key_preference', 'any')
        
        valid_candidates = []
        genre_filtered_out = 0
        
        for tid, tdata in self.tracks.items():
            # Excluir reproducidos
            if tid in play_history:
                continue
                
            # Filtrado por géneros — FIX: Usar fuzzy matching en vez de intersección exacta.
            # Con intersección exacta, allowed_genres del LLM (e.g. "Tech House") casi nunca
            # coincide con genre_tags de YouTube (e.g. "Electronic music"), vaciando el pool
            # en el 99% de los casos.
            if target_genres:
                if not self._fuzzy_genre_match(tdata['genre_tags'], target_genres):
                    genre_filtered_out += 1
                    continue
                    
            # Filtrado duro por key_preference
            if pref != 'any' and tdata['camelot_key'] and tdata['camelot_key'] != "Unknown":
                target_letter = 'A' if pref == 'minor' else 'B'
                if tdata['camelot_key'][-1] != target_letter:
                    continue
                    
            valid_candidates.append(tid)
        
        # FIX: Fallback — Si el filtro de géneros vació el pool completo, desactivar
        # el filtro de género y reintentar con todo el catálogo menos el historial.
        # Esto previene el caso donde el LLM genera géneros que no matchean con nada
        # del catálogo real de YouTube, dejando al DJ sin pistas que reproducir.
        if not valid_candidates and genre_filtered_out > 0:
            logger.warning(
                f"Fuzzy genre filter descartó {genre_filtered_out} pistas. "
                f"Fallback: desactivando filtro de género para mantener el set vivo."
            )
            for tid, tdata in self.tracks.items():
                if tid in play_history:
                    continue
                # Solo aplicar key_preference, sin filtro de género
                if pref != 'any' and tdata['camelot_key'] and tdata['camelot_key'] != "Unknown":
                    target_letter = 'A' if pref == 'minor' else 'B'
                    if tdata['camelot_key'][-1] != target_letter:
                        continue
                valid_candidates.append(tid)
            
        if not valid_candidates:
            logger.warning("Ninguna pista superó el filtrado duro (géneros + historial + key).")
            return []
            
        # ---------------------------------------------------------
        # Paso 2: Búsqueda Semántica con FAISS
        # ---------------------------------------------------------
        candidate_ids = []
        if current_track_id and current_track_id in self.tracks and self.index is not None:
            curr_emb = self.tracks[current_track_id]['embedding'].reshape(1, -1).copy()
            faiss.normalize_L2(curr_emb)
            
            # Pedimos todo a FAISS y lo filtramos por valid_candidates en orden de similitud semántica.
            # search retorna: similitud de coseno (D) y los índices de las filas (I).
            _, I = self.index.search(curr_emb, len(self.index_to_id))
            
            valid_set = set(valid_candidates)
            for idx in I[0]:
                tid = self.index_to_id[idx]
                if tid in valid_set:
                    candidate_ids.append(tid)
                    # Queremos los 50 más similares que sean válidos
                    if len(candidate_ids) == 50:
                        break
        else:
            # Si es la primera pista, el pool entero son los candidatos
            candidate_ids = valid_candidates
            
        # ---------------------------------------------------------
        # Paso 3: Scoring Multi-criterio
        # ---------------------------------------------------------
        weights = {
            'bpm': 0.35,
            'eng': 0.25,
            'cam': 0.25,
            'art': 0.15
        }
        
        curr_key = self.tracks[current_track_id]['camelot_key'] if current_track_id and current_track_id in self.tracks else None
        
        # Si es la primera pista, eliminamos el peso de Camelot y re-escalamos el resto al 100%
        if not curr_key:
            total = weights['bpm'] + weights['eng'] + weights['art']
            weights['bpm'] /= total
            weights['eng'] /= total
            weights['art'] /= total
            weights['cam'] = 0.0
            
        # Extraer artistas recientes para la penalización (últimas 3 pistas)
        recent_artists = [self.tracks[tid]['artist'] for tid in play_history[-3:] if tid in self.tracks]
        
        target_bpm = target_state.get('target_bpm', 120)
        target_energy = target_state.get('target_energy', 0.5)
        
        scored_tracks = []
        
        for tid in candidate_ids:
            t = self.tracks[tid]
            
            # -- BPM Score (Contempla doble tiempo y medio tiempo)
            bpm_diffs = [
                abs(t['bpm'] - target_bpm),
                abs(t['bpm'] * 2 - target_bpm),
                abs(t['bpm'] / 2 - target_bpm)
            ]
            min_diff = min(bpm_diffs)
            bpm_diff_pct = min_diff / max(1.0, float(target_bpm))
            bpm_score = max(0.0, 1.0 - (bpm_diff_pct / 0.08))
            
            # -- Energy Score
            eng_score = max(0.0, 1.0 - abs(t['energy'] - target_energy))
            
            # -- Camelot Score
            cam_score = self._camelot_score(curr_key, t['camelot_key']) if weights['cam'] > 0 else 0.0
            
            # -- Artist Score (Penalización de repetición proporcional)
            art_score = 1.0
            count = recent_artists.count(t['artist'])
            if count > 0:
                art_score -= 0.5 * min(1.0, count / 3.0)
                
            # -- Score Final
            final_score = (weights['bpm'] * bpm_score) + (weights['eng'] * eng_score) + \
                          (weights['cam'] * cam_score) + (weights['art'] * art_score)
            
            # Redondeos para lectura amigable
            mix_reason = f"BPM:{t['bpm']:.0f}(score:{bpm_score:.2f}) Key:{t['camelot_key']}(cam:{cam_score:.1f}) Eng:{t['energy']:.2f}(score:{eng_score:.2f}) Art:{art_score:.2f}"
            
            scored_tracks.append({
                'id': t['id'],
                'title': t['title'],
                'artist': t['artist'],
                'file_path': t['file_path'],
                'bpm': t['bpm'],
                'camelot_key': t['camelot_key'],
                'score': float(final_score),
                'mix_reason': mix_reason
            })
            
        # ---------------------------------------------------------
        # Paso 4: Ordenamiento y Formato
        # ---------------------------------------------------------
        scored_tracks.sort(key=lambda x: x['score'], reverse=True)
        results = scored_tracks[:top_k]
        
        if len(results) < top_k:
            logger.warning(f"Se pidieron {top_k} pistas pero solo {len(results)} cumplieron los filtros.")
            
        return results


if __name__ == '__main__':
    # --- MOCK / TEST DE USO ---
    import argparse
    parser = argparse.ArgumentParser(description="DJ Track Selector Test")
    parser.add_argument('--db', type=str, default='dj_features.db', help='Ruta a SQLite DB')
    args = parser.parse_args()
    
    logger.info("Instanciando TrackSelector...")
    selector = TrackSelector(args.db)
    
    target = {
        'target_bpm': 125,
        'target_energy': 0.75,
        'allowed_genres': [],
        'key_preference': 'any'
    }
    
    logger.info("Seleccionando pista INICIAL (sin historial)...")
    results = selector.select_next(target, current_track_id=None, play_history=[], top_k=3)
    for i, r in enumerate(results):
        logger.info(f"{i+1}. {r['artist']} - {r['title']} [Score: {r['score']:.2f}] ({r['mix_reason']})")
        
    if results:
        first_track_id = results[0]['id']
        logger.info(f"\nSeleccionando SEGUNDA pista (Transición desde: {results[0]['title']})...")
        results2 = selector.select_next(target, current_track_id=first_track_id, play_history=[first_track_id], top_k=3)
        for i, r in enumerate(results2):
            logger.info(f"{i+1}. {r['artist']} - {r['title']} [Score: {r['score']:.2f}] ({r['mix_reason']})")
