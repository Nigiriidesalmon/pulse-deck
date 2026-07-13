import argparse
import glob
import json
import logging
import os
import statistics
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional

import numpy as np

from pulse_deck.ffmpeg_utils import get_ffmpeg_location

logger = logging.getLogger("MixLearner")


DEFAULT_TECHNIQUES = [
    {
        "name": "smooth_blend",
        "fade_beats": 32.0,
        "loop_beats": 0.0,
        "loop_start_sec": 0.0,
        "energy_bias": 0.0,
        "bpm_tolerance": 8.0,
        "confidence": 0.55,
    },
    {
        "name": "short_cut",
        "fade_beats": 8.0,
        "loop_beats": 0.0,
        "loop_start_sec": 0.0,
        "energy_bias": 0.25,
        "bpm_tolerance": 14.0,
        "confidence": 0.45,
    },
    {
        "name": "intro_loop_blend",
        "fade_beats": 16.0,
        "loop_beats": 4.0,
        "loop_start_sec": 0.0,
        "energy_bias": 0.1,
        "bpm_tolerance": 10.0,
        "confidence": 0.5,
    },
]


def _lazy_import_librosa():
    try:
        import librosa

        return librosa
    except Exception as exc:
        raise RuntimeError(
            "mix_learner.py necesita librosa. Instala las dependencias con "
            "`pip install -r requirements.txt`."
        ) from exc


def download_mix(url: str, output_dir: str) -> str:
    """Download a YouTube mix to WAV. License is intentionally not filtered."""
    try:
        import yt_dlp
    except Exception as exc:
        raise RuntimeError("Instala yt-dlp con `pip install -r requirements.txt`.") from exc

    os.makedirs(output_dir, exist_ok=True)
    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(output_dir, "%(id)s.%(ext)s"),
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
        "postprocessor_args": ["-ar", "44100", "-ac", "2"],
        "ffmpeg_location": get_ffmpeg_location(),
        "quiet": False,
        "no_warnings": False,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        base_path = ydl.prepare_filename(info)
        wav_path = os.path.splitext(base_path)[0] + ".wav"
        if os.path.exists(wav_path):
            return os.path.abspath(wav_path)

    raise FileNotFoundError(f"No se pudo resolver el WAV descargado para {url}")


def _energy_profile(y: np.ndarray, librosa_module, frame_length: int = 2048, hop_length: int = 512) -> np.ndarray:
    rms = librosa_module.feature.rms(y=y, frame_length=frame_length, hop_length=hop_length)[0]
    if not len(rms):
        return np.array([], dtype=np.float32)
    return rms / max(float(np.max(rms)), 1e-8)


def infer_transition_profiles(file_path: str, max_duration_sec: Optional[float] = None) -> Dict[str, Any]:
    """
    Approximate DJ transition techniques from a full mix.

    This is not source separation: it looks for energy/texture novelty peaks,
    estimates how slowly the energy changes around those points, and converts
    that into practical transition presets for the live engine.
    """
    librosa = _lazy_import_librosa()
    y, sr = librosa.load(file_path, sr=22050, mono=True, duration=max_duration_sec)

    tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
    if isinstance(tempo, np.ndarray):
        tempo = float(tempo[0])
    tempo = float(tempo or 120.0)

    hop_length = 512
    energy = _energy_profile(y, librosa, hop_length=hop_length)
    if len(energy) < 16:
        return {"source": os.path.abspath(file_path), "bpm": tempo, "techniques": DEFAULT_TECHNIQUES}

    contrast = librosa.feature.spectral_contrast(y=y, sr=sr, hop_length=hop_length)
    novelty = np.abs(np.diff(energy, prepend=energy[0]))
    novelty += 0.25 * np.mean(np.abs(np.diff(contrast, axis=1, prepend=contrast[:, :1])), axis=0)

    threshold = float(np.quantile(novelty, 0.92))
    candidate_frames = np.where(novelty >= threshold)[0]
    min_gap = int((20.0 * sr) / hop_length)

    picked = []
    last = -min_gap
    for frame in candidate_frames:
        if frame - last >= min_gap:
            picked.append(int(frame))
            last = int(frame)

    techniques = []
    for frame in picked[:24]:
        before = energy[max(0, frame - min_gap):frame]
        after = energy[frame:min(len(energy), frame + min_gap)]
        if not len(before) or not len(after):
            continue

        before_mean = float(np.mean(before))
        after_mean = float(np.mean(after))
        delta = after_mean - before_mean
        slope = float(np.mean(np.abs(np.diff(energy[max(0, frame - min_gap):min(len(energy), frame + min_gap)]))))

        if abs(delta) > 0.22 or slope > 0.045:
            name = "short_cut"
            fade_beats = 8.0
            loop_beats = 0.0
        elif slope < 0.018 and abs(delta) < 0.12:
            name = "long_blend"
            fade_beats = 48.0
            loop_beats = 0.0
        else:
            name = "intro_loop_blend"
            fade_beats = 16.0
            loop_beats = 4.0

        techniques.append(
            {
                "name": name,
                "fade_beats": fade_beats,
                "loop_beats": loop_beats,
                "loop_start_sec": 0.0,
                "energy_bias": round(delta, 3),
                "bpm_tolerance": 10.0 if fade_beats >= 16.0 else 16.0,
                "confidence": round(min(0.95, 0.45 + float(novelty[frame])), 3),
            }
        )

    if not techniques:
        techniques = DEFAULT_TECHNIQUES

    grouped = {}
    for tech in techniques:
        grouped.setdefault(tech["name"], []).append(tech)

    summarized = []
    for name, values in grouped.items():
        summarized.append(
            {
                "name": name,
                "fade_beats": float(statistics.median(v["fade_beats"] for v in values)),
                "loop_beats": float(statistics.median(v["loop_beats"] for v in values)),
                "loop_start_sec": 0.0,
                "energy_bias": float(statistics.median(v["energy_bias"] for v in values)),
                "bpm_tolerance": float(statistics.median(v["bpm_tolerance"] for v in values)),
                "confidence": float(statistics.mean(v["confidence"] for v in values)),
            }
        )

    summarized.sort(key=lambda item: item["confidence"], reverse=True)
    return {
        "source": os.path.abspath(file_path),
        "analyzed_ts": datetime.now(UTC).isoformat(),
        "bpm": tempo,
        "transition_count": len(techniques),
        "techniques": summarized,
    }


class MixTechniqueLibrary:
    def __init__(self, path: str = "mix_techniques.json"):
        self.path = path
        self.techniques = self._load()

    def _load(self) -> List[Dict[str, Any]]:
        if not self.path or not os.path.exists(self.path):
            return list(DEFAULT_TECHNIQUES)
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            techniques = data.get("techniques", data if isinstance(data, list) else [])
            if techniques:
                logger.info(f"Cargadas {len(techniques)} tecnicas desde {self.path}")
                return techniques
        except Exception as exc:
            logger.warning(f"No se pudieron cargar tecnicas de mix: {exc}")
        return list(DEFAULT_TECHNIQUES)

    def choose(self, current_track: Optional[Dict[str, Any]], next_track: Dict[str, Any], target_state: Dict[str, Any]) -> Dict[str, Any]:
        current_bpm = float(current_track.get("bpm", target_state.get("target_bpm", 120)) if current_track else target_state.get("target_bpm", 120))
        next_bpm = float(next_track.get("bpm", target_state.get("target_bpm", 120)))
        bpm_delta = abs(current_bpm - next_bpm)
        target_energy = float(target_state.get("target_energy", 0.5))

        ranked = []
        for tech in self.techniques:
            tolerance = float(tech.get("bpm_tolerance", 10.0))
            confidence = float(tech.get("confidence", 0.5))
            energy_bias = abs(float(tech.get("energy_bias", 0.0)) - (target_energy - 0.5))
            score = confidence - (bpm_delta / max(tolerance, 1.0)) * 0.2 - energy_bias * 0.15
            ranked.append((score, tech))

        ranked.sort(key=lambda item: item[0], reverse=True)
        chosen = dict(ranked[0][1])
        chosen["score"] = round(float(ranked[0][0]), 3)
        return chosen


def learn_from_paths(paths: List[str], output_path: str, max_duration_sec: Optional[float] = None) -> Dict[str, Any]:
    analyses = []
    for path in paths:
        for match in glob.glob(path):
            logger.info(f"Analizando mix: {match}")
            analyses.append(infer_transition_profiles(match, max_duration_sec=max_duration_sec))

    techniques = []
    for analysis in analyses:
        techniques.extend(analysis.get("techniques", []))
    if not techniques:
        techniques = DEFAULT_TECHNIQUES

    payload = {
        "generated_ts": datetime.now(UTC).isoformat(),
        "sources": [a["source"] for a in analyses],
        "techniques": techniques,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=4)
    return payload


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    parser = argparse.ArgumentParser(description="Aprende tecnicas de transicion desde mixes de YouTube o WAV locales.")
    parser.add_argument("--url", action="append", default=[], help="URL de YouTube de un mix a descargar y analizar")
    parser.add_argument("--file", action="append", default=[], help="WAV/MP3 local o glob, por ejemplo mixes/*.wav")
    parser.add_argument("--downloads", default="./learned_mixes", help="Carpeta para mixes descargados")
    parser.add_argument("--out", default="mix_techniques.json", help="JSON de tecnicas aprendido")
    parser.add_argument("--max-duration", type=float, default=None, help="Limita segundos analizados por archivo")
    args = parser.parse_args()

    paths = list(args.file)
    for url in args.url:
        paths.append(download_mix(url, args.downloads))

    if not paths:
        parser.error("Usa --url o --file para indicar al menos un mix.")

    payload = learn_from_paths(paths, args.out, max_duration_sec=args.max_duration)
    logger.info(f"Guardadas {len(payload['techniques'])} tecnicas en {args.out}")


if __name__ == "__main__":
    main()
