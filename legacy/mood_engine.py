import json
import logging
import copy
import os
import re
from typing import List, Tuple, Dict, Any

from openai import OpenAI
import numpy as np

# Configuración del logger
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("MoodEngine")

# Modelo LLM configurable. Override con variable de entorno NVIDIA_MODEL.
# Si el modelo se depreca, se puede cambiar sin tocar código:
#   export NVIDIA_MODEL=mistralai/mistral-large-3-675b-instruct-2512
DEFAULT_MODEL = os.environ.get("NVIDIA_MODEL", "mistralai/mistral-large-3-675b-instruct-2512")
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"

# Plan por defecto en caso de falla (Offline-first fallback)
DEFAULT_PLAN = {
    "energy_curve": [0.25, 0.38, 0.52, 0.68, 0.82, 0.93, 0.88, 0.72, 0.58, 0.42],
    "bpm_progression": [82, 96, 112, 124, 128, 136, 142, 128, 118, 100],
    "allowed_genres": [
        "Hip Hop", "Trap", "Reggaeton", "Afrobeats", "Dancehall",
        "House", "Deep House", "Tech House", "Progressive House",
        "Techno", "Minimal Techno", "Melodic Techno", "Breakbeat",
        "Drum and Bass", "UK Garage", "Latin", "Pop", "R&B"
    ],
    "key_preference": "any"
}

def _is_valid_plan(plan: Dict[str, Any]) -> bool:
    try:
        energy = plan.get("energy_curve", [])
        if len(energy) != 10 or not all(0.0 <= e <= 1.0 for e in energy):
            return False
            
        bpm = plan.get("bpm_progression", [])
        if len(bpm) != 10 or not all(60 <= b <= 200 for b in bpm):
            return False
            
        if plan.get("key_preference") not in ["major", "minor", "any"]:
            return False
            
        return True
    except Exception:
        return False

def generate_set_plan(
    genres: List[str], 
    age_range: Tuple[int, int], 
    venue_vibe: str, 
    api_key: str = None, 
    output_path: str = "set_plan.json"
) -> Dict[str, Any]:
    """
    Se comunica con NVIDIA LLM para diseñar el arco del set de DJ (UNA SOLA VEZ).
    Retorna un diccionario estructurado y lo guarda a disco.
    """
    logger.info(f"Solicitando plan de set a NVIDIA LLM (Géneros: {genres}, Vibe: {venue_vibe})")
    
    # Preparamos el plan de fallback
    plan = copy.deepcopy(DEFAULT_PLAN)
    plan["allowed_genres"] = genres
    
    prompt = f"""
You are a professional DJ designing a set for an audience.
Age range: {age_range[0]}-{age_range[1]}
Venue vibe: {venue_vibe}
Requested genres: {', '.join(genres)}

Create the emotional and energetic arc of the DJ set.
You MUST respond with ONLY a raw valid JSON object. Do not use markdown formatting (no ```json or ```). 
Do not include any text before or after the JSON.
The JSON must have this exact structure:
{{
    "energy_curve": [list of 10 floats between 0.0 and 1.0, representing target energy at every 10% of the set],
    "bpm_progression": [list of 10 integers, representing target BPM at every 10% of the set],
    "allowed_genres": [list of strings, genres allowed for this set],
    "key_preference": "major" | "minor" | "any"
}}
"""

    try:
        final_api_key = api_key or os.environ.get("NVIDIA_API_KEY")
        client = OpenAI(base_url=NVIDIA_BASE_URL, api_key=final_api_key)
        
        response = client.chat.completions.create(
            model=DEFAULT_MODEL,
            max_tokens=1024,
            temperature=0.3,
            messages=[
                {"role": "user", "content": prompt}
            ]
        )
        
        content = response.choices[0].message.content.strip()
        
        # Limpieza de seguridad con regex
        match = re.search(r'\{.*\}', content, re.DOTALL)
        if match:
            content = match.group(0)
            
        parsed_plan = json.loads(content)
        
        # Validación estructural estricta
        if _is_valid_plan(parsed_plan):
            plan = parsed_plan
            logger.info("✅ Plan de set generado con éxito desde el LLM.")
        else:
            logger.warning("❌ JSON inválido o con valores fuera de rango. Usando fallback.")
            
    except Exception as e:
        logger.warning(f"❌ Fallo al comunicarse con el LLM o procesar la respuesta: {e}. Usando plan fallback.")
        
    try:
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(plan, f, indent=4)
        logger.info(f"Plan guardado localmente en {output_path}")
    except Exception as e:
        logger.error(f"Fallo crítico al guardar el plan en disco ({output_path}): {e}")
        
    return plan

class ArcPlanner:
    """
    Motor en tiempo real para leer el plan offline y proveer el estado objetivo en cada momento.
    NO REALIZA PETICIONES A RED.
    """
    def __init__(self, plan_path: str = "set_plan.json"):
        self.plan_path = plan_path
        self.plan = self._load_plan()
        
    def _load_plan(self) -> Dict[str, Any]:
        try:
            with open(self.plan_path, 'r', encoding='utf-8') as f:
                plan = json.load(f)
                
            if _is_valid_plan(plan):
                logger.info(f"Cargado plan de set desde '{self.plan_path}'")
                return plan
            else:
                logger.warning(f"El plan en '{self.plan_path}' no es válido. Usando fallback.")
                return copy.deepcopy(DEFAULT_PLAN)
                
        except Exception as e:
            logger.error(f"No se pudo cargar '{self.plan_path}': {e}. Usando fallback.")
            return copy.deepcopy(DEFAULT_PLAN)
            
    def get_target_state(self, elapsed_pct: float) -> Dict[str, Any]:
        """
        Interpola linealmente los valores de energía y BPM en función del porcentaje transcurrido del set.
        """
        # Clamp a [0.0, 1.0] por seguridad
        elapsed_pct = max(0.0, min(1.0, elapsed_pct))
        
        energy_curve = self.plan.get("energy_curve", DEFAULT_PLAN["energy_curve"])
        bpm_progression = self.plan.get("bpm_progression", DEFAULT_PLAN["bpm_progression"])
        
        # Mapeamos los 10 puntos a lo largo del dominio [0.0, 1.0]
        x_vals_energy = np.linspace(0.0, 1.0, len(energy_curve))
        x_vals_bpm = np.linspace(0.0, 1.0, len(bpm_progression))
        
        # Interpolación lineal
        target_energy = float(np.interp(elapsed_pct, x_vals_energy, energy_curve))
        target_bpm = int(round(np.interp(elapsed_pct, x_vals_bpm, bpm_progression)))
        
        state = {
            "target_energy": target_energy,
            "target_bpm": target_bpm,
            "allowed_genres": self.plan.get("allowed_genres", []),
            "key_preference": self.plan.get("key_preference", "any")
        }
        
        logger.debug(f"Target state at {elapsed_pct*100:.1f}%: {state}")
        return state

if __name__ == '__main__':
    # --- PRUEBA DE INTEGRACIÓN CON NVIDIA LLM ---
    # Usa NVIDIA_API_KEY del entorno. Si no existe, caerá al fallback offline.
    logger.info("--- Iniciando prueba de Mood Engine ---")
    
    mock_file = "mock_set_plan.json"
    try:
        plan = generate_set_plan(
            genres=["Tech House", "Minimal"],
            age_range=(25, 40),
            venue_vibe="Warehouse rave",
            output_path=mock_file
        )
        
        logger.info("Instanciando ArcPlanner en modo Offline...")
        planner = ArcPlanner(mock_file)
        
        # Simulamos pedir el estado al 45% del set (elapsed_pct = 0.45)
        target_pct = 0.45
        state = planner.get_target_state(target_pct)
        
        logger.info(f"▶ Estado Objetivo al {target_pct * 100}% del set:")
        logger.info(f"   Energía: {state['target_energy']:.2f}")
        logger.info(f"   BPM:     {state['target_bpm']}")
        logger.info(f"   Key:     {state['key_preference']}")
        logger.info(f"   Géneros: {state['allowed_genres']}")
    finally:
        if os.path.exists(mock_file):
            os.remove(mock_file)
            logger.info("Limpiado archivo mock de prueba.")
