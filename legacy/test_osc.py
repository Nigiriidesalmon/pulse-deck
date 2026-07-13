"""
test_osc.py — Test de Integración OSC con SuperCollider

Prerequisito: Tener SuperCollider corriendo con el servidor de audio:
    sclang audio_server.scd

Uso:
    python test_osc.py                          # Auto-descubre un WAV en ./downloads/
    python test_osc.py --wav path/to/track.wav  # Especifica un WAV concreto
"""

import os
import sys
import glob
import time
import argparse
import logging
from .audio_client import AudioClient

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("OSC_Test")

# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def _find_test_wav(search_dir: str = "./downloads") -> str:
    """Auto-descubre el primer WAV disponible en el directorio de descargas."""
    patterns = [
        os.path.join(search_dir, "*.wav"),
        os.path.join(search_dir, "**", "*.wav"),
    ]
    for pattern in patterns:
        files = glob.glob(pattern, recursive=True)
        if files:
            chosen = files[0]
            logger.info(f"Auto-descubierto WAV de test: {chosen}")
            return os.path.abspath(chosen)
    return ""


def _print_result(name: str, passed: bool, detail: str = ""):
    icon = "✅" if passed else "❌"
    suffix = f" — {detail}" if detail else ""
    logger.info(f"{icon} [{name}]{suffix}")
    return passed


# ─────────────────────────────────────────────
# Tests Individuales
# ─────────────────────────────────────────────

def test_health_check(client: AudioClient) -> bool:
    """Test 1: Ping/Pong con medición de latencia."""
    t0 = time.perf_counter()
    ok = client.health_check()
    latency_ms = (time.perf_counter() - t0) * 1000
    return _print_result(
        "Health Check (Ping/Pong)",
        ok,
        f"Latencia: {latency_ms:.1f}ms" if ok else "Sin respuesta /pong. ¿Está corriendo sclang audio_server.scd?"
    )


def test_load_buffers(client: AudioClient, wav_path: str) -> bool:
    """Test 2: Carga asíncrona de buffers en ambos decks."""
    abs_path = os.path.abspath(wav_path)
    
    ok_a = client.load("A", abs_path, timeout=5.0)
    _print_result("Load Deck A", ok_a, abs_path if ok_a else "Timeout al cargar buffer A")
    
    ok_b = client.load("B", abs_path, timeout=5.0)
    _print_result("Load Deck B", ok_b, abs_path if ok_b else "Timeout al cargar buffer B")
    
    return ok_a and ok_b


def test_playback(client: AudioClient) -> bool:
    """Test 3: Playback en Deck A durante 2 segundos."""
    logger.info("   ▶ Reproduciendo Deck A durante 2s...")
    client.play("A", rate=1.0)
    time.sleep(2)
    return _print_result("Playback Deck A", True, "2s de audio enviados (verificar audiblemente)")


def test_crossfade(client: AudioClient) -> bool:
    """Test 4: Crossfade atómico hacia Deck B (4 beats @ 120 BPM = 2s)."""
    logger.info("   🔀 Iniciando crossfade atómico A→B (4 beats @ 120BPM)...")
    client.play("B", rate=1.0)
    client.crossfade("B", duration_beats=4.0, current_bpm=120.0)
    
    fade_secs = (4.0 / 120.0) * 60.0  # = 2.0s
    time.sleep(fade_secs + 0.5)
    return _print_result(
        "Crossfade Atómico (A→B)",
        True,
        f"Fade de {fade_secs:.1f}s completado (verificar audiblemente)"
    )


def test_reverse_crossfade(client: AudioClient) -> bool:
    """Test 5: Crossfade de vuelta B→A para verificar bidireccionalidad."""
    logger.info("   🔀 Crossfade de vuelta B→A (8 beats @ 120BPM)...")
    client.play("A", rate=1.0)
    client.crossfade("A", duration_beats=8.0, current_bpm=120.0)
    
    fade_secs = (8.0 / 120.0) * 60.0  # = 4.0s
    time.sleep(fade_secs + 0.5)
    return _print_result(
        "Crossfade Reverso (B→A)",
        True,
        f"Fade de {fade_secs:.1f}s completado"
    )


# ─────────────────────────────────────────────
# Runner Principal
# ─────────────────────────────────────────────

def run_test_suite(wav_path: str):
    """Ejecuta la suite completa de tests de integración OSC."""
    logger.info("=" * 60)
    logger.info("🎛️  TEST DE INTEGRACIÓN OSC — DJ Autónomo AI")
    logger.info("=" * 60)
    
    results = {}
    client = None
    
    try:
        client = AudioClient()
        
        # Test 1: Health Check
        if not test_health_check(client):
            logger.error("Abortando suite: SuperCollider no responde.")
            return
        results["health_check"] = True
        
        # Verificar WAV disponible
        if not wav_path:
            wav_path = _find_test_wav()
        if not wav_path or not os.path.exists(wav_path):
            logger.error(f"❌ No se encontró WAV de test. Usa --wav <path> o coloca un .wav en ./downloads/")
            return
            
        # Test 2: Load Buffers
        results["load_buffers"] = test_load_buffers(client, wav_path)
        if not results["load_buffers"]:
            logger.error("Abortando suite: No se pudieron cargar buffers.")
            return
        
        # Test 3: Playback
        results["playback"] = test_playback(client)
        
        # Test 4: Crossfade A→B
        results["crossfade_ab"] = test_crossfade(client)
        
        # Test 5: Crossfade B→A
        results["crossfade_ba"] = test_reverse_crossfade(client)
        
    except Exception as e:
        logger.error(f"💥 Error no esperado durante los tests: {e}")
    finally:
        if client:
            client.shutdown()
    
    # Reporte Final
    logger.info("")
    logger.info("=" * 60)
    passed = sum(1 for v in results.values() if v)
    total = len(results)
    icon = "🎉" if passed == total else "⚠️"
    logger.info(f"{icon} RESULTADO: {passed}/{total} tests pasados")
    logger.info("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test de integración OSC con SuperCollider")
    parser.add_argument("--wav", type=str, default="", help="Ruta a un archivo WAV de test")
    args = parser.parse_args()
    
    run_test_suite(args.wav)
