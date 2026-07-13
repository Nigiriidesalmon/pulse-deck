import time
import threading
import queue
import logging
import sqlite3
from typing import Optional

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel

from .audio_client import AudioClient
from .mood_engine import ArcPlanner
from .track_selector import TrackSelector

try:
    from .mix_learner import MixTechniqueLibrary
except Exception:
    MixTechniqueLibrary = None

# Configuración del logger
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("SetOrchestrator")


def get_track_duration(db_path: str, track_id: str) -> float:
    """Helper ligero para extraer la duración exacta de SQLite (ya que el selector no la devuelve)."""
    try:
        with sqlite3.connect(db_path) as conn:
            c = conn.cursor()
            c.execute("SELECT duration_sec FROM tracks WHERE id = ?", (track_id,))
            row = c.fetchone()
            if row and row[0]:
                return float(row[0])
        raise ValueError(f"No se encontró duración para el track {track_id}")
    except Exception as e:
        logger.error(f"Error extrayendo duración para {track_id}: {e}")
        raise


class EnergyOverride(BaseModel):
    target_energy: float


class SetOrchestrator:
    def __init__(
        self,
        db_path: str = "dj_features.db",
        plan_path: str = "set_plan.json",
        techniques_path: str = "mix_techniques.json",
    ):
        logger.info("Inicializando módulos de Inteligencia, Selector y Audio...")
        self.planner = ArcPlanner(plan_path)
        self.selector = TrackSelector(db_path)
        self.audio = AudioClient()
        self.technique_library = MixTechniqueLibrary(techniques_path) if MixTechniqueLibrary else None
        
        # Estado Compartido del Set
        self.lock = threading.Lock()
        self.current_channel = "A"
        self.current_track = None
        self.current_track_start_time = None
        self.current_track_duration = 0.0
        self.play_history = []
        self.is_loading = False
        
        self.start_time = None
        self.duration_min = 60
        
        # Variables de Control Dinámico (API)
        self.abort_load = threading.Event()
        self.energy_override = None
        self.override_expiry = 0.0
        
        # Cola segura inter-hilo (Tamaño 1: el track "Cued")
        self.next_track_queue = queue.Queue(maxsize=1)
        self.stop_event = threading.Event()
        
        # Verificar integridad con SuperCollider
        if not self.audio.health_check():
            logger.warning("SuperCollider no respondió al ping inicial. El set puede fallar si sclang no está activo.")

    def _get_elapsed_pct(self):
        if not self.start_time:
            return 0.0
        total_elapsed = time.time() - self.start_time
        return min(1.0, total_elapsed / (self.duration_min * 60.0))

    def _run_api(self):
        """Hilo 3: Expone el panel de control remoto vía REST"""
        app = FastAPI(title="Autonomic DJ Control API")
        
        @app.post("/skip")
        def skip_track():
            self.abort_load.set()
            with self.lock:
                # Vaciar forzosamente la preselección cued para recalcular desde cero
                while not self.next_track_queue.empty():
                    self.next_track_queue.get()
                    
                # Adelantar el reloj al punto de mezcla (fuerza remaining_time <= 30)
                if self.current_track_start_time and self.current_track_duration > 0:
                    self.current_track_start_time = time.time() - self.current_track_duration + 30.0
            logger.info("⏭ [API] SKIP manual solicitado. Reloj adelantado y vaciando cola para transición inmediata.")
            return {"status": "skip_initiated"}
            
        @app.post("/override_energy")
        def override_energy(data: EnergyOverride):
            with self.lock:
                # Restringimos el input por seguridad
                safe_energy = max(0.0, min(1.0, data.target_energy))
                self.energy_override = safe_energy
                self.override_expiry = time.time() + 300.0  # Dura 5 minutos
            logger.info(f"⚡ [API] OVERRIDE: Energía forzada a {safe_energy} durante los próximos 5 minutos.")
            return {"status": "override_active", "target_energy": safe_energy, "duration_sec": 300}
            
        # Ejecutar servidor ASGI sin bloquear (ya estamos en un hilo)
        uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")

    def _preselection_loop(self):
        """Hilo 2: El cerebro predictivo (Busca y Carga)"""
        logger.info("Cerebro Predictivo en línea. Vigiliando la cola de armado...")
        
        while not self.stop_event.is_set():
            if self.next_track_queue.empty():
                with self.lock:
                    pct = self._get_elapsed_pct()
                    curr_track_id = self.current_track['id'] if self.current_track else None
                    history = list(self.play_history)
                    
                    # Chequeo de expiración de override
                    now = time.time()
                    if self.energy_override is not None:
                        if now < self.override_expiry:
                            use_override = self.energy_override
                        else:
                            logger.info("⚡ Override expirado. Retornando a la curva del ArcPlanner.")
                            self.energy_override = None
                            use_override = None
                    else:
                        use_override = None
                
                # 1. Obtener coordenadas emocionales target
                target_state = self.planner.get_target_state(pct)
                if use_override is not None:
                    target_state['target_energy'] = use_override
                    
                # 2. Correr motor de recomendación híbrida (Fase 4)
                results = self.selector.select_next(target_state, curr_track_id, history, top_k=1)
                
                if results:
                    best_track = results[0]
                    with self.lock:
                        current_track_snapshot = dict(self.current_track) if self.current_track else None
                    if self.technique_library:
                        technique = self.technique_library.choose(current_track_snapshot, best_track, target_state)
                    else:
                        technique = {
                            "name": "smooth_blend",
                            "fade_beats": 32.0,
                            "loop_beats": 0.0,
                            "loop_start_sec": 0.0,
                        }
                    logger.info(f"🔮 TRACK CUED: {best_track['artist']} - {best_track['title']} [{best_track['bpm']}BPM]")
                    logger.info(f"   ↳ Razón: {best_track['mix_reason']}")
                    
                    with self.lock:
                        if self.is_loading:
                            is_loading_now = True
                        else:
                            is_loading_now = False
                            self.is_loading = True
                            target_channel = self.current_channel if not self.current_track else ("B" if self.current_channel == "A" else "A")
                            
                    if is_loading_now:
                        time.sleep(0.5)
                        continue
                            
                    try:
                        duration = get_track_duration(self.selector.db_path, best_track['id'])
                    except Exception as e:
                        logger.critical(f"Pista corrupta ignorada (sin duración): {e}")
                        with self.lock:
                            self.is_loading = False
                            self.play_history.append(best_track['id'])
                        continue
                        
                    try:
                        # 3. Cargar el buffer en SC sincrónicamente
                        success = self.audio.load(target_channel, best_track['file_path'], timeout=5.0)
                        
                        if self.abort_load.is_set():
                            logger.info("Abortando pista recién cargada por detección de skip manual.")
                            self.abort_load.clear()
                            continue
                        
                        if success:
                            self.next_track_queue.put({
                                'track': best_track,
                                'deck': target_channel,
                                'duration': duration,
                                'technique': technique,
                            })
                            logger.info(f"✅ Buffer armado y listo en Deck {target_channel} ({duration/60:.1f} min).")
                        else:
                            logger.error(f"❌ Fallo al cargar en SC. Reintentando...")
                            time.sleep(3)
                    finally:
                        with self.lock:
                            self.is_loading = False
                else:
                    logger.warning("No hay pistas viables en DB. Reintentando...")
                    time.sleep(3)
            
            # Polling suave
            time.sleep(0.5)

    def _playback_loop(self):
        """Hilo 1: El Cronometrador de Transiciones (Dispara y Mezcla)"""
        logger.info("Motor de Tiempo de Reproducción activo.")
        
        while not self.stop_event.is_set():
            now = time.time()
            
            with self.lock:
                has_current_track = self.current_track is not None
                remaining_time = 0.0
                if self.current_track_start_time and self.current_track_duration > 0:
                    remaining_time = self.current_track_duration - (now - self.current_track_start_time)
            
            # --- CASO A: Arranque de la Sesión (Primera pista) ---
            if not has_current_track and not self.next_track_queue.empty():
                cued = self.next_track_queue.get()
                next_track = cued['track']
                duration = cued['duration']
                
                with self.lock:
                    self.current_track = next_track
                    self.play_history.append(next_track['id'])
                    self.current_track_duration = duration
                    self.current_track_start_time = time.time()
                    self.current_channel = cued['deck']
                    
                logger.info(f"▶🔥 DANDO PLAY AL INICIO DEL SET: {next_track['title']} ({duration/60:.1f} min)")
                self.audio.play(self.current_channel, rate=1.0)
                continue
                
            # --- CASO B: Es Hora de Mezclar (Tiempo agotado) ---
            if has_current_track and remaining_time <= 30.0:
                if not self.next_track_queue.empty():
                    cued = self.next_track_queue.get()
                    next_track = cued['track']
                    target_channel = cued['deck']
                    duration = cued['duration']
                    technique = cued.get('technique') or {}
                    
                    logger.info(f"🔀 INICIANDO CROSSFADE hacia Deck {target_channel} ({next_track['title']} - {duration/60:.1f} min)")
                    
                    current_bpm = self.current_track['bpm']
                    if current_bpm <= 0: current_bpm = 120.0

                    loop_beats = float(technique.get('loop_beats') or 0.0)
                    if loop_beats > 0:
                        loop_start_sec = float(technique.get('loop_start_sec') or 0.0)
                        self.audio.loop(target_channel, loop_start_sec, loop_beats, current_bpm)
                        time.sleep(min(4.0, (loop_beats / current_bpm) * 60.0))

                    # Disparar la pista entrante (que ya estaba cargada)
                    self.audio.play(target_channel, rate=1.0)

                    fade_beats = float(technique.get('fade_beats') or 32.0)
                    logger.info(
                        f"Aplicando tecnica {technique.get('name', 'smooth_blend')}: "
                        f"fade={fade_beats} beats, loop={loop_beats} beats"
                    )
                    self.audio.crossfade(target_channel, duration_beats=fade_beats, current_bpm=current_bpm)
                    
                    # Intercambiar estado protegido
                    with self.lock:
                        self.current_channel = target_channel
                        self.current_track = next_track
                        self.play_history.append(next_track['id'])
                        self.current_track_duration = duration
                        # Reset del timer considerando que SC ya empezó a reproducir la cabecera del wav
                        self.current_track_start_time = time.time()
            
            # Chequeo dinámico: sleep corto (0.1s) si estamos cerca de la mezcla o sin pista
            if not has_current_track or remaining_time < 60.0:
                time.sleep(0.1)
            else:
                time.sleep(1.0)

    def start_set(self, duration_min: int):
        """Punto de entrada maestro. Lanza los tres hilos y bloquea hasta SIGINT."""
        self.duration_min = duration_min
        self.start_time = time.time()
        
        logger.info(f"🚀 INICIANDO SET AUTOMATIZADO. Duración objetivo: {duration_min} minutos.")
        
        # 1. Thread API (Daemon para auto-cerrado)
        api_thread = threading.Thread(target=self._run_api, daemon=True)
        api_thread.start()
        
        # 2. Threads Core
        playback_thread = threading.Thread(target=self._playback_loop)
        preselection_thread = threading.Thread(target=self._preselection_loop)
        
        playback_thread.start()
        preselection_thread.start()
        
        try:
            # Mantener vivo el hilo principal
            while not self.stop_event.is_set():
                time.sleep(1)
        except KeyboardInterrupt:
            logger.warning("KeyboardInterrupt (SIGINT) interceptado.")
        finally:
            self._shutdown()
            playback_thread.join(timeout=10)
            preselection_thread.join(timeout=10)

    def _shutdown(self):
        """Cierre ultra-limpio simulando un Fade-Out Maestro hackeando el XFade."""
        if self.stop_event.is_set():
            return
            
        logger.info("🛑 Deteniendo Orquestador y desvinculando SC...")
        self.stop_event.set()
        
        if self.current_track:
            logger.info("Iniciando Fade-Out algorítmico de 8 beats hacia canal vacío...")
            with self.lock:
                target_channel = "B" if self.current_channel == "A" else "A"
                current_bpm = self.current_track['bpm']
                if current_bpm <= 0:
                    current_bpm = 120.0
                
            # Hack: Crossfade hacia el canal inactivo *sin* enviarle `/play`.
            self.audio.crossfade(target_channel, duration_beats=8.0, current_bpm=current_bpm)
            
            fade_duration_secs = (8.0 / current_bpm) * 60.0
            time.sleep(fade_duration_secs + 1.0)
            
        self.audio.shutdown()
        logger.info("Servidor OSC desconectado limpiamente. Set Terminado.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="DJ Autonomo - Orquestador Core")
    parser.add_argument("--db", type=str, default="dj_features.db", help="Ruta a DB SQLite")
    parser.add_argument("--plan", type=str, default="set_plan.json", help="Ruta al Plan de Set (JSON)")
    parser.add_argument("--duration", type=int, default=60, help="Duración del set (minutos)")
    parser.add_argument("--techniques", type=str, default="mix_techniques.json", help="Ruta al JSON aprendido por mix_learner.py")
    args = parser.parse_args()
    
    # Arrancar Sistema
    orchestrator = SetOrchestrator(db_path=args.db, plan_path=args.plan, techniques_path=args.techniques)
    orchestrator.start_set(duration_min=args.duration)
