"""
J.A.R.V.I.S. 2.0 — Speech-to-Text Engine
Priority:
  1. Groq Whisper large-v3-turbo (~0.25s, language="it" + custom Italian/Tech glossary!)
  2. Google Speech Recognition (it-IT, ~0.35s) + Smart Phonetic Tech Normalizer
"""

import asyncio
import io
import logging
import os
import re
import time
import wave
from pathlib import Path
from typing import Optional

import httpx
import numpy as np
import speech_recognition as sr

log = logging.getLogger("jarvis.stt")

SECRETS_FILE = Path.home() / ".config/jarvis/secrets.env"

# Glossary passed to Groq Whisper large-v3-turbo so mixed IT+EN tech terms are transcribed 99%+ accurately
GROQ_TECH_PROMPT = (
    "Comandi vocali in italiano per Jarvis su Arch Linux e Hyprland: "
    "dock on, dock off, dock up, dock down, dock status, Docker, container, "
    "lab, homelab, Raspberry Pi, Pi-hole, Syncthing, Tailscale, "
    "health, check-up, bat, batteria, bt, Bluetooth, wifi, audio, mon, monitor, mem, myip, wall, dotsave, "
    "eco, balanced, performance, kitty, terminale, Firefox, Discord, Notion, Notion Calendar, VS Code, "
    "workspace 1, workspace 2, workspace 3, Arduino, ESP32, sensore, LED, timer, "
    "vai in standby, buonanotte, Buongiorno Jarvis, Hey Jarvis."
)

# Smart phonetic normalizer for common Italian ASR slips (especially on fallback Google STT)
PHONETIC_FIXES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bdock\s+onorevole\b", re.I), "dock on"),
    (re.compile(r"\bdoc\s+on\b", re.I), "dock on"),
    (re.compile(r"\bdoc\s+off\b", re.I), "dock off"),
    (re.compile(r"\bdoc\s+up\b", re.I), "dock up"),
    (re.compile(r"\bdoc\s+down\b", re.I), "dock down"),
    (re.compile(r"\blo\s+emlab\b", re.I), "l'homelab"),
    (re.compile(r"\bemlab\b|\bhome\s*lab\b|\bomelab\b|\bhomlab\b", re.I), "homelab"),
    (re.compile(r"\b(?:comando\s+)?held\b|\bcomando\s+alt\b|\bcomando\s+elf\b", re.I), "health"),
    (re.compile(r"\bby\s*hall\b|\bpai\s*ol\b|\bpi\s*hole\b|\bpie\s*hole\b", re.I), "pihole"),
    (re.compile(r"\bstand\s+by\b", re.I), "standby"),
    (re.compile(r"\bseguimi\s+il\s+comando\b", re.I), "eseguimi il comando"),
    (re.compile(r"\bchitti\b|\bkitti\b", re.I), "kitty"),
    (re.compile(r"\bdot\s*save\b|\bdots\s+save\b", re.I), "dotsave"),
    (re.compile(r"\bgiarvis\b|\bgervis\b|\bgarvis\b|\bcharvis\b", re.I), "Jarvis"),
]


def load_secret(key_name: str) -> str:
    val = os.environ.get(key_name, "").strip()
    if val:
        return val
    if SECRETS_FILE.exists():
        for line in SECRETS_FILE.read_text().splitlines():
            line = line.strip()
            if line.startswith(f"{key_name}="):
                v = line.split("=", 1)[1].strip().strip("\"'")
                if v:
                    return v
    return ""


def load_groq_key() -> str:
    return load_secret("GROQ_API_KEY")


def remove_dc(samples: np.ndarray) -> np.ndarray:
    ac = samples.astype(np.float32)
    ac -= float(np.mean(ac))
    return np.clip(ac, -32767.0, 32767.0).astype(np.int16)


def normalize_pcm(pcm: np.ndarray) -> np.ndarray:
    clean = remove_dc(pcm)
    peak = int(np.max(np.abs(clean))) if len(clean) else 0
    if 150 < peak < 18000:
        gain = min(10.0, 22000.0 / peak)
        return np.clip(clean.astype(np.float32) * gain, -32767, 32767).astype(np.int16)
    return clean


def apply_phonetic_fixes(text: str) -> str:
    s = text.strip()
    for pat, repl in PHONETIC_FIXES:
        s = pat.sub(repl, s)
    return re.sub(r"\s+", " ", s).strip()


def pcm_to_wav_bytes(pcm: np.ndarray, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


class STTEngine:
    def __init__(self) -> None:
        self.recognizer = sr.Recognizer()
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=2.5))
        self.groq_key = load_groq_key()
        self._last_key_check = time.monotonic()

    def refresh_key(self) -> str:
        now = time.monotonic()
        if now - self._last_key_check > 5.0:
            self.groq_key = load_groq_key()
            self._last_key_check = now
        return self.groq_key

    @property
    def backend_name(self) -> str:
        return "GROQ-WHISPER-V3" if self.refresh_key() else "GOOGLE-IT"

    async def transcribe(self, pcm_int16: np.ndarray) -> str:
        # Guard against near-silent noise bursts that trigger Whisper 'Grazie.' hallucinations
        clean = remove_dc(pcm_int16)
        rms = float(np.sqrt(np.mean(clean.astype(np.float32) ** 2)))
        if rms < 110.0:
            log.debug("Skipping near-silent audio clip (rms=%.1f)", rms)
            return ""
        norm = normalize_pcm(clean)
        t0 = time.monotonic()
        key = self.refresh_key()

        if key:
            txt = await self._transcribe_groq(norm, key)
            if txt is not None:
                fixed = apply_phonetic_fixes(txt)
                log.info("STT [Groq whisper-large-v3, %.2fs]: %r", time.monotonic() - t0, fixed)
                return fixed

        txt = await self._transcribe_google(norm)
        fixed = apply_phonetic_fixes(txt)
        log.info("STT [Google it-IT, %.2fs]: %r", time.monotonic() - t0, fixed)
        return fixed

    async def _transcribe_groq(self, pcm: np.ndarray, api_key: str) -> Optional[str]:
        wav_bytes = pcm_to_wav_bytes(pcm, 16000)
        try:
            resp = await self._http.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": ("speech.wav", wav_bytes, "audio/wav")},
                data={
                    "model": "whisper-large-v3",
                    "language": "it",
                    "prompt": GROQ_TECH_PROMPT,
                    "response_format": "verbose_json",
                    "temperature": "0",
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                segs = data.get("segments") or []
                if segs:
                    good = [
                        s.get("text", "").strip()
                        for s in segs
                        if s.get("no_speech_prob", 0.0) < 0.55 and s.get("avg_logprob", -0.5) > -0.85
                    ]
                    return " ".join(good).strip()
                return (data.get("text") or "").strip()
            log.warning("Groq STT HTTP %s: %s", resp.status_code, resp.text[:160])
        except Exception as e:
            log.warning("Groq STT failed (%s) — falling back to Google it-IT", e)
        return None

    async def _transcribe_google(self, pcm: np.ndarray) -> str:
        audio_data = sr.AudioData(pcm.tobytes(), 16000, 2)
        loop = asyncio.get_running_loop()

        def _call() -> str:
            try:
                return self.recognizer.recognize_google(audio_data, language="it-IT").strip()
            except sr.UnknownValueError:
                return ""
            except Exception as e:
                log.warning("Google STT error: %s", e)
                return ""

        return await loop.run_in_executor(None, _call)

    async def close(self) -> None:
        await self._http.aclose()
