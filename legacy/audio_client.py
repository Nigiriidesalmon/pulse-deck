import os
import time
import threading
import logging
from pythonosc.udp_client import SimpleUDPClient
from pythonosc.osc_server import BlockingOSCUDPServer
from pythonosc.dispatcher import Dispatcher

# Configurar logging a nivel INFO
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

class AudioClient:
    def __init__(self, sc_ip: str = "127.0.0.1", sc_port: int = 57120, listen_ip: str = "127.0.0.1", listen_port: int = 5005):
        """
        Inicializa el cliente de audio OSC.
        :param sc_ip: IP de SuperCollider.
        :param sc_port: Puerto de escucha de SuperCollider.
        :param listen_ip: IP local para recibir respuestas de SC.
        :param listen_port: Puerto local para recibir respuestas de SC.
        """
        self.sc_ip = sc_ip
        self.sc_port = sc_port
        self.listen_ip = listen_ip
        self.listen_port = listen_port

        # 1. Configuración del Servidor UDP (en hilo separado) para recibir repuestas
        self.dispatcher = Dispatcher()
        self.dispatcher.map("/pong", self._on_pong)
        self.dispatcher.map("/done", self._on_done)

        self.server = BlockingOSCUDPServer((self.listen_ip, self.listen_port), self.dispatcher)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

        # 2. Configuración del Cliente UDP para enviar comandos
        self.client = SimpleUDPClient(self.sc_ip, self.sc_port)
        
        # HACK CRÍTICO: Reasignar el socket de envío del cliente para que sea el MISMO socket
        # en el que escucha nuestro servidor. Así, cuando SuperCollider responda "a la IP/puerto 
        # del emisor" usando addr.sendMsg(), el puerto será exactamente el self.listen_port (5005).
        self.client._sock = self.server.socket 

        # Eventos para bloquear y sincronizar hilos
        self._pong_event = threading.Event()
        self._done_event = threading.Event()

    def _sc_path(self, filepath: str) -> str:
        """Normalize paths for SuperCollider, including Windows backslashes."""
        return os.path.abspath(filepath).replace("\\", "/")

    def _on_pong(self, address, *args):
        self._pong_event.set()

    def _on_done(self, address, *args):
        # args[0] contendría el nombre del canal devuelto por SC si quisiéramos verificarlo
        self._done_event.set()

    def health_check(self) -> bool:
        """
        Envía un /ping a SC y espera el /pong.
        :return: True si responde antes de 0.5s, False si falla.
        """
        self._pong_event.clear()
        logging.info("Sending /ping to SuperCollider...")
        self.client.send_message("/ping", [])
        
        is_up = self._pong_event.wait(timeout=0.5)
        if is_up:
            logging.info("Health check OK: Received /pong from SuperCollider.")
        else:
            logging.warning("Health check Timeout: No /pong received within 0.5s.")
            
        return is_up

    def load(self, canal: str, filepath: str, timeout: float = 2.0) -> bool:
        """
        Carga un WAV a RAM de forma asíncrona bloqueando el hilo de ejecución.
        :param canal: "A" o "B"
        :param filepath: Ruta absoluta al archivo .wav
        :param timeout: Tiempo de espera máximo en segundos.
        """
        self._done_event.clear()
        sc_filepath = self._sc_path(filepath)
        logging.info(f"Loading '{sc_filepath}' into channel {canal}...")
        self.client.send_message("/load", [canal, sc_filepath])
        
        # Timeout de seguridad configurable (2.0s por defecto)
        success = self._done_event.wait(timeout=timeout)
        if success:
            # Sleep adicional para asegurar el volcado a RAM por completo
            time.sleep(0.05)
            logging.info(f"Successfully loaded file into channel {canal}.")
            return True
        else:
            logging.error(f"Timeout ({timeout}s) exceeded while loading file into channel {canal}. SC might have failed.")
            return False

    def play(self, canal: str, rate: float = 1.0):
        """
        Inicia la reproducción en un canal específico.
        """
        logging.info(f"Playing channel {canal} at rate {rate}.")
        self.client.send_message("/play", [canal, float(rate)])

    def loop(self, canal: str, start_sec: float, duration_beats: float, bpm: float, rate: float = 1.0):
        """
        Starts a beat-length loop on a channel. The buffer must already be loaded.
        This is intentionally simple: the orchestrator can use it as a short
        pre-transition fill before releasing into normal playback.
        """
        if bpm <= 0:
            bpm = 120.0
        loop_secs = max(0.25, (float(duration_beats) / float(bpm)) * 60.0)
        logging.info(
            f"Looping channel {canal}: start={start_sec:.2f}s, "
            f"duration={loop_secs:.2f}s ({duration_beats} beats @ {bpm} BPM)."
        )
        self.client.send_message("/loop", [canal, float(start_sec), float(loop_secs), float(rate)])

    def crossfade(self, target_canal: str, duration_beats: float, current_bpm: float):
        """
        Ejecuta el crossfade igual-potencia hacia el canal objetivo.
        Envía un solo mensaje OSC /xfade atómico que fusiona set + trigger
        en el mismo callback de SuperCollider, eliminando race conditions UDP.
        """
        logging.info(f"Crossfading to channel {target_canal} over {duration_beats} beats at {current_bpm} BPM.")
        dur_secs = (duration_beats / current_bpm) * 60.0
        target_pan = -1.0 if target_canal == "A" else 1.0
        
        # Mensaje atómico: SC hace set() + trigger en el mismo OSCdef callback
        self.client.send_message("/xfade", [target_pan, dur_secs])

    def shutdown(self):
        """
        Apaga el servidor OSC limpiamente.
        """
        logging.info("Shutting down audio client...")
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    # Instanciamos el cliente
    client = AudioClient()
    
    # 1. Health check
    if client.health_check():
        
        # 2. Cargar canales (se asume que SC está corriendo y el puerto 57120 escucha)
        # Se utilizan paths mockeados a fines de demostración
        logging.info("Sending load commands (these might timeout if the dummy wavs don't exist in SC)...")
        client.load("A", "/tmp/mock_track_a.wav")
        client.load("B", "/tmp/mock_track_b.wav")
        
        # 3. Reproducir canal A con un rate opcional
        client.play("A", rate=1.0)
        
        # 4. Iniciar crossfade al canal B, 16 beats de duración a 120 BPM
        client.crossfade("B", duration_beats=16.0, current_bpm=120.0)
    
    # Pausa corta para ver que los mensajes asíncronos en logs se resuelvan antes de matar el proceso
    time.sleep(1.0)
    client.shutdown()
