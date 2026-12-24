"""
J.A.R.V.I.S. 3.0 — Ultra-Fast Text-to-Speech Engine
Primary: Piper TTS local (`it_IT-riccardo-x_low` — ~65ms/sentence on CPU!) + Stark HUD FX
Alternative: Microsoft Edge TTS (`it-IT-DiegoNeural` + Stark HUD FX, switchable via `jarvis voice diego`)
Playback routed through `jarvis_aec_sink` so PipeWire WebRTC AEC3 cancels 100% of Jarvis's own voice!
"""

import asyncio
import io
import logging
import random
import subprocess
import time
import wave
from pathlib import Path
from typing import Any, Optional

import edge_tts

log = logging.getLogger("jarvis.tts")

HOME = Path.home()
PIPER_MODEL = HOME / ".local/share/jarvis/piper/it_IT-riccardo-x_low.onnx"
PIPER_GREET_DIR = HOME / ".local/share/jarvis/sounds/piper_riccardo"
DIEGO_GREET_DIR = HOME / ".local/share/jarvis/sounds/diego_deep"

# Subtle Stark HUD vocal polish (crisp presence + tiny holographic shimmer + tight dynamics)
STARK_VOICE_AF = (
    "highpass=f=90,"
    "equalizer=f=180:t=q:w=1.2:g=2.0,"
    "equalizer=f=3100:t=q:w=1.4:g=3.2,"
    "aecho=0.92:0.88:12|22:0.10|0.04,"
    "acompressor=threshold=-16dB:ratio=3:attack=8:release=80:makeup=2"
)

GREET_CLIPS = {
    "greet_1.wav": "Sì, a tua disposizione.",
    "greet_2.wav": "Dimmi tutto.",
    "greet_3.wav": "Cosa ti serve?",
    "buongiorno.wav": "Buongiorno, sistemi operativi.",
    "goodbye.wav": "Perfetto, torno in standby.",
    "timer_done.wav": "Attenzione, il timer è scaduto.",
}


def has_pipewire_node(node_name: str, kind: str = "sinks") -> bool:
    try:
        out = subprocess.check_output(["pactl", "list", "short", kind], text=True, stderr=subprocess.DEVNULL)
        return any(node_name in line for line in out.splitlines())
    except Exception:
        return False


class TTSEngine:
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.piper: Any = None
        self.engine = cfg.get("tts_engine", "piper").lower()
        self.stark_fx = bool(cfg.get("stark_voice_fx", True))
        self.aec_sink_available = has_pipewire_node("jarvis_aec_sink", "sinks")
        self._play_proc: Optional[asyncio.subprocess.Process] = None

    @property
    def backend_label(self) -> str:
        return "PIPER" if (self.engine == "piper" and self.piper is not None) else "DIEGO"

    def load_sync(self) -> None:
        if self.engine != "piper":
            return
        if not PIPER_MODEL.exists():
            log.warning("Piper model missing (%s) — falling back to DiegoNeural", PIPER_MODEL)
            self.engine = "diego"
            return
        try:
            from piper import PiperVoice
            t0 = time.monotonic()
            self.piper = PiperVoice.load(str(PIPER_MODEL))
            log.info("Piper TTS (riccardo) loaded in %.2fs", time.monotonic() - t0)
            self._ensure_piper_greetings_sync()
        except Exception as e:
            log.warning("Piper load failed (%s) — falling back to DiegoNeural", e)
            self.engine = "diego"

    def _piper_synth_wav_sync(self, text: str) -> bytes:
        chunks = list(self.piper.synthesize(text))
        pcm_bytes = b"".join(c.audio_int16_bytes for c in chunks)
        sr = self.piper.config.sample_rate
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm_bytes)
        raw_wav = buf.getvalue()
        if not self.stark_fx:
            return raw_wav
        cmd = [
            "ffmpeg", "-loglevel", "error", "-f", "wav", "-i", "pipe:0",
            "-af", STARK_VOICE_AF, "-f", "wav", "-ar", "44100", "-ac", "1", "pipe:1",
        ]
        res = subprocess.run(cmd, input=raw_wav, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return res.stdout if res.returncode == 0 and res.stdout else raw_wav

    def _ensure_piper_greetings_sync(self) -> None:
        PIPER_GREET_DIR.mkdir(parents=True, exist_ok=True)
        for fname, text in GREET_CLIPS.items():
            target = PIPER_GREET_DIR / fname
            if target.exists() and target.stat().st_size > 2000:
                continue
            target.write_bytes(self._piper_synth_wav_sync(text))
            log.info("Pre-cached Piper greeting: %s", fname)

    def pick_greeting(self, is_morning: bool = False) -> tuple[Optional[Path], str]:
        gdir = PIPER_GREET_DIR if (self.engine == "piper" and PIPER_GREET_DIR.exists()) else DIEGO_GREET_DIR
        if is_morning and (gdir / "buongiorno.wav").exists():
            return gdir / "buongiorno.wav", GREET_CLIPS["buongiorno.wav"]
        wavs = sorted(gdir.glob("greet_*.wav"))
        if wavs:
            c = random.choice(wavs)
            return c, GREET_CLIPS.get(c.name, "Dimmi tutto.")
        return None, ""

    def clip_path(self, name: str) -> Optional[Path]:
        primary = PIPER_GREET_DIR if self.engine == "piper" else DIEGO_GREET_DIR
        for d in (primary, DIEGO_GREET_DIR, PIPER_GREET_DIR):
            p = d / name
            if p.exists():
                return p
        return None

    async def synthesize_wav(self, text: str) -> bytes:
        t0 = time.monotonic()
        if self.engine == "piper" and self.piper is not None:
            loop = asyncio.get_running_loop()
            wav_bytes = await loop.run_in_executor(None, self._piper_synth_wav_sync, text)
            log.info("TTS [Piper riccardo, %.0fms, %d chars]", (time.monotonic() - t0) * 1000, len(text))
            return wav_bytes

        # DiegoNeural Stark FX
        voice = self.cfg.get("tts_voice", "it-IT-DiegoNeural")
        rate = self.cfg.get("tts_rate", "+7%")
        pitch = self.cfg.get("tts_pitch", "-7Hz")
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        chunks = []
        async for ch in comm.stream():
            if ch["type"] == "audio":
                chunks.append(ch["data"])
        mp3 = b"".join(chunks)
        if not mp3:
            return b""
        ff_cmd = ["ffmpeg", "-loglevel", "error", "-i", "pipe:0"]
        if self.stark_fx:
            ff_cmd += ["-af", STARK_VOICE_AF]
        ff_cmd += ["-f", "wav", "-ar", "44100", "-ac", "1", "pipe:1"]
        ff = await asyncio.create_subprocess_exec(
            *ff_cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        wav_bytes, _ = await ff.communicate(mp3)
        log.info("TTS [Edge %s, %.0fms, %d chars]", voice, (time.monotonic() - t0) * 1000, len(text))
        return wav_bytes

    def _paplay_cmd(self, file_path: Optional[Path] = None) -> list[str]:
        cmd = ["paplay"]
        if self.aec_sink_available:
            cmd += ["--device=jarvis_aec_sink"]
        if file_path is not None:
            cmd.append(str(file_path))
        return cmd

    async def play_wav_bytes(self, wav_bytes: bytes) -> None:
        if not wav_bytes:
            return
        self.stop()
        self._play_proc = await asyncio.create_subprocess_exec(
            *self._paplay_cmd(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await self._play_proc.communicate(wav_bytes)
        except asyncio.CancelledError:
            self.stop()
            raise

    async def play_file(self, path: Path, wait: bool = True) -> None:
        if not path.exists():
            return
        self.stop()
        self._play_proc = await asyncio.create_subprocess_exec(
            *self._paplay_cmd(path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if wait:
            try:
                await self._play_proc.wait()
            except asyncio.CancelledError:
                self.stop()
                raise

    def stop(self) -> None:
        if self._play_proc is not None and self._play_proc.returncode is None:
            try:
                self._play_proc.kill()
            except Exception:
                pass
        self._play_proc = None
