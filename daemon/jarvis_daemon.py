#!/usr/bin/env python3
"""
J.A.R.V.I.S. 2.0 — Modular Voice Assistant Daemon (v6)
- Audio: PipeWire WebRTC AEC3 (`jarvis_mic_aec` + `jarvis_aec_sink`) for real speaker barge-in & noise suppression
- Wake-word: "Hey Jarvis" (openWakeWord) + "Buongiorno Jarvis" (Silero VAD + STT)
- STT: Groq whisper-large-v3-turbo (0.25s + IT/Tech glossary) with automatic Google it-IT + phonetic normalizer fallback
- Dual Brain:
    * Tier 1: Modular local plugins (system, homelab, timers, calendar, arduino) — 0.1s-0.6s, zero sandbox!
    * Tier 2: Persistent warm AGY (`gemini-4-hydrogen-low`, stream-json) — Notion MCP, web search, complex PC tasks
- TTS: Local Kokoro-82M (`im_nicola`) + Stark HUD FX (fallback DiegoNeural) with live sentence streaming
"""

import argparse
import asyncio
import datetime
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import numpy as np
import openwakeword
import websockets
from openwakeword.model import Model as OWWModel

# Allow sibling imports from ~/dotfiles/jarvis/{daemon,plugins}
JARVIS_ROOT = Path(__file__).resolve().parent.parent
if str(JARVIS_ROOT) not in sys.path:
    sys.path.insert(0, str(JARVIS_ROOT))
if str(JARVIS_ROOT / "daemon") not in sys.path:
    sys.path.insert(0, str(JARVIS_ROOT / "daemon"))

from brain import GroqBrain
from commands import CommandPlaybook
from stt import STTEngine, load_groq_key, remove_dc
from tts import TTSEngine, has_pipewire_node
from plugins.timers import TimersPlugin

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("jarvis")

HOME = Path.home()
CONFIG_PATH = HOME / ".config/jarvis/config.json"
HUD_DIR = HOME / "dotfiles/jarvis/hud"
AGY_BIN = Path.home() / ".local/bin/agy"
ROME_TZ = ZoneInfo("Europe/Rome")

DEFAULT_CONFIG = {
    "conversation_id": "",
    "model": "gemini-4-neon-high",
    "wake_word": "hey_jarvis_v0.1",
    "wake_threshold": 0.45,
    "silence_timeout_sec": 15,
    "workspace_id": 3,
    "ws_host": "127.0.0.1",
    "ws_port": 8765,
    "agy_workspace": str(HOME / ".local/share/jarvis/workspace"),
    "agy_add_dir": str(HOME),
    "dock_usb_id": "0bda:8153",
    "groq_model": "openai/gpt-oss-120b",
    "tts_engine": "piper",
    "tts_voice": "it-IT-DiegoNeural",
    "tts_rate": "+7%",
    "tts_pitch": "-7Hz",
    "stark_voice_fx": True,
    "gcal_ics_url": "",
    "arduino_baud": 115200,
}

CLOSE_PHRASES = (
    "vai in standby",
    "vai in stand by",
    "torna in standby",
    "torna in stand by",
    "metti in standby",
    "metti in stand by",
    "in standby",
    "in stand by",
    "chiudi chiamata",
    "chiudi la chiamata",
    "termina chiamata",
    "basta così",
    "basta cosi",
    "buonanotte",
    "spegni jarvis",
    "spegniti",
    "chiuditi",
    "stop jarvis",
    "ci vediamo dopo",
)


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except Exception as e:
            log.warning("Failed to parse %s: %s", CONFIG_PATH, e)
    return cfg


def is_dock_connected(usb_id: str) -> bool:
    try:
        vid, pid = usb_id.lower().split(":")
        for dev in Path("/sys/bus/usb/devices").iterdir():
            vf, pf = dev / "idVendor", dev / "idProduct"
            if vf.exists() and pf.exists():
                if (
                    vf.read_text().strip().lower() == vid
                    and pf.read_text().strip().lower() == pid
                ):
                    return True
    except Exception:
        pass
    return False


def read_cpu_ram() -> tuple[int, int]:
    ram_pct = 0
    try:
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2:
                mem[parts[0].rstrip(":")] = int(parts[1])
        total = mem.get("MemTotal", 1)
        avail = mem.get("MemAvailable", total)
        ram_pct = int(round((1.0 - avail / total) * 100))
    except Exception:
        pass
    cpu_pct = 0
    try:
        load1 = os.getloadavg()[0]
        cores = os.cpu_count() or 1
        cpu_pct = min(100, int(round((load1 / cores) * 100)))
    except Exception:
        pass
    return cpu_pct, ram_pct


def clean_for_tts(text: str) -> str:
    s = re.sub(r"```[\s\S]*?```", " Ho preparato il codice. ", text)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"https?://\S+", "", s)
    s = s.replace("\u202f", " ").replace("\u2011", "-").replace("°C", " gradi").replace("°", " gradi")
    s = re.sub(r"(\d)\s*%", r"\1 per cento", s)
    s = re.sub(r"\bGB\b", "giga", s)
    s = re.sub(r"\bMB\b", "mega", s)
    s = re.sub(r"[#*_~>|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


class AgyStreamClient:
    """Single persistent warm AGY CLI process over NDJSON stream-json."""

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.proc: Optional[asyncio.subprocess.Process] = None
        self._lock = asyncio.Lock()

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def ensure_started(self) -> bool:
        if self.is_running():
            return True

        ws_dir = Path(self.cfg["agy_workspace"])
        ws_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(AGY_BIN),
            "--model", self.cfg.get("model", "gemini-4-neon-high"),
            "--mode", "auto",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
        ]
        if self.cfg.get("conversation_id"):
            cmd += ["--resume", self.cfg["conversation_id"]]
        if self.cfg.get("agy_add_dir"):
            cmd += ["--add-dir", self.cfg["agy_add_dir"]]

        env = os.environ.copy()
        env["LANG"] = "it_IT.UTF-8"
        env["LC_ALL"] = "it_IT.UTF-8"
        env["TZ"] = "Europe/Rome"

        log.info("Starting persistent AGY stream-json (%s)...", self.cfg.get("model"))
        self.proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(ws_dir),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert self.proc.stdout is not None
        try:
            init_line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=15.0)
            if not init_line:
                err = (await self.proc.stderr.read()).decode("utf-8", errors="replace") if self.proc.stderr else ""
                log.error("AGY init failed: %s", err[:240])
                await self.shutdown()
                return False
            log.info("AGY stream-json warm & ready.")
            return True
        except Exception as e:
            log.error("AGY init timeout: %s", e)
            await self.shutdown()
            return False

    async def ask(
        self,
        user_text: str,
        on_delta: Optional[Callable[[str], None]] = None,
        on_tool: Optional[Callable[[str], None]] = None,
    ) -> str:
        async with self._lock:
            if not await self.ensure_started():
                return "Non riesco a collegarmi al motore AI."
            assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None

            now_it = datetime.datetime.now(ROME_TZ)
            days_it = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
            stamp = f"{days_it[now_it.weekday()]} {now_it.strftime('%d/%m/%Y %H:%M')} (Europe/Rome)"
            full_prompt = (
                f"[Contesto J.A.R.V.I.S. — {stamp}. Rispondi in italiano chiaro, senza ripetere il mio nome. "
                f"Di default resta sintetico (1-2 frasi), MA se l'utente chiede di approfondire o essere esaustivo "
                f"dai una risposta completa e dettagliata.]\n{user_text}"
            )
            req = json.dumps({"event": "user", "message": {"content": full_prompt}}) + "\n"
            try:
                self.proc.stdin.write(req.encode("utf-8"))
                await self.proc.stdin.drain()
            except Exception:
                await self.shutdown()
                if not await self.ensure_started():
                    return "Errore di connessione con il motore AI."
                assert self.proc and self.proc.stdin and self.proc.stdout
                self.proc.stdin.write(req.encode("utf-8"))
                await self.proc.stdin.drain()

            streamed = ""
            final_resp = ""
            t0 = time.monotonic()

            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    await self.shutdown()
                    break
                raw = line.decode("utf-8", errors="replace").strip()
                if not raw.startswith("{"):
                    continue
                try:
                    ev = json.loads(raw)
                except Exception:
                    continue

                etype = ev.get("event")
                if etype == "step_update":
                    su = ev.get("step_update", {})
                    stype = su.get("step_type", "")
                    delta = su.get("text_delta", "")
                    if stype == "agent_response" and delta:
                        streamed += delta
                        if on_delta:
                            on_delta(clean_for_tts(streamed))
                    elif stype and stype not in ("user_input", "agent_response"):
                        if on_tool:
                            on_tool(f"EXEC // {stype.replace('_', ' ').upper()}")
                elif etype == "result":
                    res = ev.get("result", {})
                    final_resp = (res.get("response") or streamed).strip()
                    log.info("AGY turn completed in %.2fs", time.monotonic() - t0)
                    break
                elif etype == "error":
                    log.warning("AGY stream error: %s", ev)
                    break

            return (final_resp or streamed).strip()

    async def shutdown(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            if self.proc.returncode is None:
                try:
                    self.proc.terminate()
                    await asyncio.wait_for(self.proc.wait(), timeout=2.5)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
        self.proc = None


class JarvisDaemon:
    def __init__(self, cfg: dict[str, Any], launch_hud: bool = True):
        self.cfg = cfg
        self.launch_hud = launch_hud
        self.state = "STANDBY"
        self.agy = AgyStreamClient(cfg)
        self.brain = GroqBrain(cfg, self)
        self.playbook = CommandPlaybook()
        self.stt = STTEngine()
        self.tts = TTSEngine(cfg)
        self.aec_active = has_pipewire_node("jarvis_mic_aec", "sources")
        self.timers_plugin = TimersPlugin()

        self.ws_clients: set[Any] = set()
        self.hud_proc: Optional[subprocess.Popen] = None
        self.running = True

        # HUD state (only last user prompt + last Jarvis reply, plus live collapsible terminal!)
        self.last_user_text: str = ""
        self.last_jarvis_text: str = ""
        self.messages: list[dict[str, str]] = []
        self.active_tool = ""
        self.hud_toast = ""
        self.hud_toast_until = 0.0
        self.terminal_visible: bool = False
        self.terminal_title: str = ""
        self.terminal_lines: deque[str] = deque(maxlen=60)
        self.user_typing: bool = False
        self._turn_muted: bool = False
        self.mic_level = 0.0
        self.tts_level = 0.0
        self.bands = [0.0] * 24
        self.silence_remaining = float(cfg["silence_timeout_sec"])
        self.last_activity_ts = time.monotonic()
        self.wake_cooldown_until = 0.0
        self.last_wake_score = 0.0

        # Speech capture (1.04s pre-roll so initial syllables are NEVER clipped!)
        self._preroll: deque[np.ndarray] = deque(maxlen=13)
        self._utterance: list[np.ndarray] = []
        self._in_speech = False
        self._speech_start_ts = 0.0
        self._last_speech_ts = 0.0
        self._checking_buongiorno = False
        self._barge_in_frames = 0
        self._closing = False

        # Telemetry
        self.cpu_pct = 0
        self.ram_pct = 0
        self.dock_connected = is_dock_connected(cfg["dock_usb_id"])
        self.homelab_online = False

        self.oww: Optional[OWWModel] = None
        self._mic_proc: Optional[asyncio.subprocess.Process] = None
        self._mon_proc: Optional[asyncio.subprocess.Process] = None
        self._tts_worker_task: Optional[asyncio.Task] = None
        self._turn_task: Optional[asyncio.Task] = None
        self._active_tts_queue: Optional[asyncio.Queue[Optional[str]]] = None
        self._state_lock = asyncio.Lock()

    def _load_local_models(self) -> None:
        mdir = Path(openwakeword.__file__).parent / "resources" / "models"
        model_path = mdir / f"{self.cfg['wake_word']}.onnx"
        log.info("Loading openWakeWord + Silero VAD: %s", model_path.name)
        self.oww = OWWModel(wakeword_model_paths=[str(model_path)], vad_threshold=0.35)
        self.tts.load_sync()

    def set_toast(self, label: str, dur: float = 4.5) -> None:
        if label:
            self.hud_toast = label
            self.hud_toast_until = time.monotonic() + dur

    def open_terminal_panel(self, title: str, initial_line: str = "") -> None:
        self.terminal_title = title
        self.terminal_lines.clear()
        if initial_line:
            for ln in initial_line.splitlines():
                self.terminal_lines.append(ln)
        self.terminal_visible = True

    def append_terminal_line(self, line: str) -> None:
        self.terminal_visible = True
        for ln in line.splitlines():
            self.terminal_lines.append(ln)

    def clear_terminal_panel(self) -> None:
        self.terminal_visible = False
        self.terminal_title = ""
        self.terminal_lines.clear()

    async def say_ack(self, text: str) -> None:
        """Called by plugins/brain to immediately speak a short natural ack while running (skipped if muted)."""
        if self._turn_muted:
            return
        if self._active_tts_queue is not None and text:
            self._active_tts_queue.put_nowait(text)

    async def announce_alert(self, text: str, clip_name: Optional[str] = None) -> None:
        """Used by background plugins (like Timers) when an alert fires."""
        log.info("ALERT: %s", text)
        self.ensure_hud_running()
        self.focus_workspace()
        self._push_message("jarvis", text)
        self.set_toast("TIMER // SCADUTO", 8.0)
        clip = self.tts.clip_path(clip_name) if clip_name else None
        if clip:
            await self.tts.play_file(clip, wait=True)
        else:
            wav = await self.tts.synthesize_wav(text)
            await self.tts.play_wav_bytes(wav)

    def ensure_hud_running(self) -> None:
        if not self.launch_hud:
            return
        if self.hud_proc is not None and self.hud_proc.poll() is None:
            return
        chk = subprocess.run(
            ["pgrep", "-f", "quickshell -p .*jarvis/hud"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if chk.returncode == 0:
            return
        log.info("Launching Quickshell HUD on Workspace %s", self.cfg["workspace_id"])
        self.hud_proc = subprocess.Popen(
            ["quickshell", "-p", str(HUD_DIR)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def is_hud_open(self) -> bool:
        if self.hud_proc is not None and self.hud_proc.poll() is None:
            return True
        chk = subprocess.run(
            ["pgrep", "-f", "quickshell -p .*jarvis/hud"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return chk.returncode == 0

    def close_hud(self) -> None:
        if self.hud_proc is not None and self.hud_proc.poll() is None:
            self.hud_proc.terminate()
            try:
                self.hud_proc.wait(timeout=2)
            except Exception:
                self.hud_proc.kill()
        self.hud_proc = None
        subprocess.run(
            ["pkill", "-f", "quickshell -p .*jarvis/hud"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def focus_workspace(self) -> None:
        ws = int(self.cfg["workspace_id"])
        try:
            subprocess.Popen(
                ["hyprctl", "dispatch", f"hl.dsp.workspace({ws})"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            log.warning("hyprctl workspace switch failed: %s", e)

    def _push_message(self, role: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if role == "user":
            self.last_user_text = text
            self.last_jarvis_text = ""
        else:
            self.last_jarvis_text = text
        pair: list[dict[str, str]] = []
        if self.last_user_text:
            pair.append({"role": "user", "text": self.last_user_text})
        if self.last_jarvis_text:
            pair.append({"role": "jarvis", "text": self.last_jarvis_text})
        self.messages = pair

    def _reset_speech(self) -> None:
        self._utterance.clear()
        self._in_speech = False
        self._speech_start_ts = 0.0
        self._last_speech_ts = 0.0
        self._barge_in_frames = 0

    async def wake(self, source: str = "wakeword", initial_command: str = "") -> None:
        async with self._state_lock:
            if self.state != "STANDBY":
                return
            log.info("=== J.A.R.V.I.S. 3.0 WAKE (%s) ===", source)
            is_morning = "buongiorno" in source.lower()
            wav_path, g_text = self.tts.pick_greeting(is_morning)

            self.state = "SPEAKING"
            self.active_tool = ""
            self.last_user_text = ""
            self.last_jarvis_text = ""
            self.messages = []
            self.clear_terminal_panel()
            self._reset_speech()
            self.last_activity_ts = time.monotonic()
            self.silence_remaining = float(self.cfg["silence_timeout_sec"])

            self.ensure_hud_running()
            self.focus_workspace()

            if initial_command:
                log.info("One-shot command after wake-word: %r", initial_command)
                self._turn_task = asyncio.create_task(self.handle_text_command(initial_command))
                return

            if wav_path:
                self._push_message("jarvis", g_text)
                await self.tts.play_file(wav_path, wait=True)

            if self.state == "SPEAKING":
                self._reset_speech()
                self.last_activity_ts = time.monotonic()
                self.state = "LISTENING"
                log.info("Ready — LISTENING (%s | AEC=%s)", self.stt.backend_name, self.aec_active)

    async def standby(self, reason: str = "manual", close_window: bool = True, speak_goodbye: bool = False) -> None:
        async with self._state_lock:
            was_active = self.state != "STANDBY"
            if not was_active and not (close_window and self.is_hud_open()):
                return
            log.info("=== J.A.R.V.I.S. STANDBY (%s, close_window=%s) ===", reason, close_window)
            self._closing = True
            cur = asyncio.current_task()
            if self._turn_task and not self._turn_task.done() and self._turn_task is not cur:
                self._turn_task.cancel()
            if self._tts_worker_task and not self._tts_worker_task.done() and self._tts_worker_task is not cur:
                self._tts_worker_task.cancel()
            self.tts.stop()
            self._reset_speech()
            self.active_tool = ""

            if speak_goodbye:
                clip = self.tts.clip_path("goodbye.wav")
                if clip:
                    self.state = "SPEAKING"
                    self._push_message("jarvis", "Perfetto, torno in standby.")
                    await self.tts.play_file(clip, wait=True)

            self.state = "STANDBY"
            self._closing = False
            self.silence_remaining = float(self.cfg["silence_timeout_sec"])
            self.wake_cooldown_until = time.monotonic() + 1.8
            if self.oww is not None:
                try:
                    self.oww.reset()
                except Exception:
                    pass
            if close_window:
                self.brain._pending_email = None
                self.last_user_text = ""
                self.last_jarvis_text = ""
                self.messages = []
                self.clear_terminal_panel()
                self.user_typing = False
                self.close_hud()

    async def toggle(self) -> str:
        if self.state != "STANDBY" or self.is_hud_open():
            await self.standby(reason="toggle", close_window=True, speak_goodbye=False)
        else:
            await self.wake(source="toggle")
        return self.state

    async def _check_buongiorno(self, pcm_int16: np.ndarray) -> None:
        """Secondary STT wake-word catcher: catches 'Buongiorno/Ehi/Hey/Ciao Jarvis' + one-shot commands!"""
        if self._checking_buongiorno or self.state != "STANDBY":
            return
        clean_pcm = remove_dc(pcm_int16)
        rms = float(np.sqrt(np.mean(clean_pcm.astype(np.float32) ** 2))) / 3500.0
        if rms < 0.025:
            return
        self._checking_buongiorno = True
        try:
            txt = await self.stt.transcribe(clean_pcm)
            if not txt:
                return
            clean = re.sub(r"[^a-zàèéìòù0-9 ]", "", txt.lower()).strip()
            m = re.search(
                r"\b(hey|ehi|ei|ae|ciao|ok|buongiorno|buon giorno)\s+(jarvis|giarvis|gervis|garvis)\b(.*)$",
                clean,
            )
            if m and self.state == "STANDBY":
                prefix = m.group(1)
                trailing = m.group(3).strip()
                src = "buongiorno_jarvis" if "giorno" in prefix else f"stt_wake({prefix})"
                log.info("STT wake-word matched! (%r -> src=%s, cmd=%r)", txt, src, trailing)
                if self.oww is not None:
                    self.oww.reset()
                init_cmd = trailing if len(trailing) >= 5 else ""
                await self.wake(source=src, initial_command=init_cmd)
        finally:
            self._checking_buongiorno = False

    async def _stream_tts_worker(self, queue: asyncio.Queue[Optional[str]]) -> None:
        audio_q: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=4)

        async def producer() -> None:
            try:
                while True:
                    sent = await queue.get()
                    if sent is None:
                        await audio_q.put(None)
                        return
                    try:
                        wav = await self.tts.synthesize_wav(sent)
                        if wav:
                            await audio_q.put(wav)
                    except Exception as e:
                        log.warning("TTS chunk error: %s", e)
            except asyncio.CancelledError:
                raise

        prod_task = asyncio.create_task(producer())
        try:
            while True:
                wav = await audio_q.get()
                if wav is None or self.state == "STANDBY":
                    break
                self.state = "SPEAKING"
                await self.tts.play_wav_bytes(wav)
                if self.state != "SPEAKING":
                    break
                if audio_q.empty() and self.active_tool:
                    self.state = "THINKING"
        except asyncio.CancelledError:
            self.tts.stop()
            raise
        finally:
            prod_task.cancel()

    async def handle_utterance(self, pcm_int16: np.ndarray) -> None:
        try:
            self.state = "THINKING"
            self.active_tool = f"STT // {self.stt.backend_name}"
            self.last_activity_ts = time.monotonic()

            text = await self.stt.transcribe(pcm_int16)
            if self.state == "STANDBY":
                return

            low = re.sub(r"[^a-zàèéìòù0-9 ]", "", text.lower()).strip()
            if len(low) < 2:
                self.active_tool = ""
                self.last_activity_ts = time.monotonic()
                self.state = "LISTENING"
                return

            await self.handle_text_command(text)
        except asyncio.CancelledError:
            self.tts.stop()
            raise
        except Exception as e:
            log.exception("handle_utterance error: %s", e)
            self.active_tool = ""
            if self.state != "STANDBY":
                self.last_activity_ts = time.monotonic()
                self.state = "LISTENING"

    async def handle_text_command(self, text: str, muted: bool = False) -> None:
        try:
            self._turn_muted = muted
            self.state = "THINKING"
            self.last_activity_ts = time.monotonic()
            self.clear_terminal_panel()
            low = re.sub(r"[^a-zàèéìòù0-9 ]", "", text.lower()).strip()
            self._push_message("user", text)

            # Check standby / goodnight close phrases
            if any(p in low for p in CLOSE_PHRASES) or low in ("basta", "stop", "chiudi"):
                self.active_tool = ""
                await self.standby(reason=f"voice_phrase({low})", close_window=True, speak_goodbye=not muted)
                return

            # === LEVEL 0: DETERMINISTIC PLAYBOOK (`commands.yaml` + pre-cached instant WAV!) ===
            cmd_entry = self.playbook.match(text)
            if cmd_entry is not None:
                log.info("Level-0 playbook match: %s (muted=%s)", cmd_entry.id, muted)
                self.set_toast(cmd_entry.toast)
                self.active_tool = cmd_entry.toast
                if cmd_entry.exec_cmd:
                    self.open_terminal_panel(cmd_entry.id, f"$ {cmd_entry.exec_cmd}")
                elif cmd_entry.hypr_exec:
                    self.open_terminal_panel(cmd_entry.id, f"$ {cmd_entry.hypr_exec}")
                ok, err_speech = await self.playbook.execute(cmd_entry, self.cfg)
                if self.terminal_visible:
                    self.append_terminal_line("[ok]" if ok else "[error]")
                self.active_tool = ""
                if err_speech:
                    self._push_message("jarvis", err_speech)
                    if not muted:
                        self.state = "SPEAKING"
                        wav = await self.tts.synthesize_wav(err_speech)
                        await self.tts.play_wav_bytes(wav)
                elif cmd_entry.say:
                    self._push_message("jarvis", cmd_entry.say)
                    if not muted:
                        self.state = "SPEAKING"
                        if cmd_entry.wav_path and cmd_entry.wav_path.exists():
                            await self.tts.play_file(cmd_entry.wav_path, wait=True)
                        else:
                            wav = await self.tts.synthesize_wav(cmd_entry.say)
                            await self.tts.play_wav_bytes(wav)
                if self.state in ("SPEAKING", "THINKING"):
                    self._reset_speech()
                    self.last_activity_ts = time.monotonic()
                    self.state = "LISTENING"
                    log.info("Level-0 turn done — LISTENING")
                return

            tts_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
            self._active_tts_queue = tts_queue
            tts_worker = asyncio.create_task(self._stream_tts_worker(tts_queue))
            self._tts_worker_task = tts_worker

            # === PRIMARY BRAIN: Groq 120B Native Function Calling (~0.3s!) ===
            if load_groq_key():
                self.active_tool = "GROQ // 120B"
                reply = await self.brain.respond(text)
            else:
                self.active_tool = "AGY // ELABORAZIONE"
                reply = await self.agy.ask(text)

            if self.state == "STANDBY" or tts_worker.cancelled():
                tts_worker.cancel()
                return

            clean_reply = clean_for_tts(reply) or "Fatto."
            self._push_message("jarvis", clean_reply)

            if not muted:
                # Enqueue final reply sentence-by-sentence (and split long clauses >70 chars for faster DiegoNeural start)
                for part in re.split(r"(?<=[.!?])\s+", clean_reply):
                    p_clean = part.strip()
                    if not p_clean:
                        continue
                    if len(p_clean) > 75 and (", " in p_clean or "; " in p_clean):
                        sub_parts = re.split(r"(?<=[,;])\s+", p_clean)
                        buf = ""
                        for sp in sub_parts:
                            if buf and len(buf) + len(sp) > 65:
                                tts_queue.put_nowait(buf.strip())
                                buf = sp
                            else:
                                buf = f"{buf} {sp}".strip() if buf else sp
                        if buf:
                            tts_queue.put_nowait(buf.strip())
                    else:
                        tts_queue.put_nowait(p_clean)
            tts_queue.put_nowait(None)

            self.active_tool = ""
            try:
                await tts_worker
            except asyncio.CancelledError:
                return
            finally:
                self._tts_worker_task = None
                self._active_tts_queue = None
                self._turn_muted = False

            if self.state in ("SPEAKING", "THINKING"):
                self._reset_speech()
                self.last_activity_ts = time.monotonic()
                self.state = "LISTENING"
                log.info("Turn done — LISTENING")

        except asyncio.CancelledError:
            self.tts.stop()
            self._turn_muted = False
            raise
        except Exception as e:
            log.exception("handle_text_command error: %s", e)
            if self._tts_worker_task and not self._tts_worker_task.done():
                self._tts_worker_task.cancel()
            self._tts_worker_task = None
            self._active_tts_queue = None
            self.active_tool = ""
            self._turn_muted = False
            self._push_message("jarvis", "Si è verificato un errore temporaneo, riprova pure.")
            if self.state != "STANDBY":
                self.last_activity_ts = time.monotonic()
                self.state = "LISTENING"

    def build_payload(self) -> dict[str, Any]:
        now = time.monotonic()
        toast = self.hud_toast if now < self.hud_toast_until else ""
        return {
            "state": self.state,
            "micLevel": round(self.mic_level, 3),
            "ttsLevel": round(self.tts_level, 3),
            "bands": [round(b, 3) for b in self.bands],
            "silenceRemaining": round(max(0.0, self.silence_remaining), 1),
            "silenceTimeout": self.cfg["silence_timeout_sec"],
            "activeTool": self.active_tool or toast,
            "messages": self.messages,
            "lastUser": self.last_user_text,
            "lastJarvis": self.last_jarvis_text,
            "terminalVisible": self.terminal_visible,
            "terminalTitle": self.terminal_title,
            "terminalOutput": "\n".join(self.terminal_lines),
            "cpu": self.cpu_pct,
            "ram": self.ram_pct,
            "dockConnected": self.dock_connected,
            "homelabOnline": self.homelab_online,
            "aecActive": self.aec_active,
            "sttBackend": self.stt.backend_name,
            "ttsBackend": self.tts.backend_label,
            "brainBackend": "GROQ-QWEN3.8" if load_groq_key() else "AGY",
            "timerRemaining": self.timers_plugin.remaining_seconds(),
            "conversationId": self.cfg.get("conversation_id", ""),
            "wakeScore": round(self.last_wake_score, 3),
        }

    async def mic_loop(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._load_local_models)
        assert self.oww is not None

        frame_bytes = 1280 * 2  # 80ms @ 16kHz
        ww_key = self.cfg["wake_word"]
        thresh = float(self.cfg["wake_threshold"])

        while self.running:
            self.aec_active = has_pipewire_node("jarvis_mic_aec", "sources")
            parec_cmd = [
                "parec",
                "--format=s16le",
                "--rate=16000",
                "--channels=1",
                "--latency-msec=40",
            ]
            if self.aec_active:
                parec_cmd.insert(1, "--device=jarvis_mic_aec")

            try:
                self._mic_proc = await asyncio.create_subprocess_exec(
                    *parec_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                assert self._mic_proc.stdout is not None
                log.info("PipeWire mic stream started (16kHz mono | AEC=%s)", self.aec_active)

                while self.running:
                    buf = await self._mic_proc.stdout.readexactly(frame_bytes)
                    samples = remove_dc(np.frombuffer(buf, dtype=np.int16))
                    rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 3200.0
                    self.mic_level = min(1.0, rms)
                    now = time.monotonic()

                    if self.state == "LISTENING":
                        self._update_bands(samples)
                        self._preroll.append(samples.copy())
                        vad = float(self.oww.vad.predict(samples))
                        # Hysteresis: 0.40 to start speech, 0.25 to keep recording soft syllables!
                        vad_need = 0.25 if self._in_speech else 0.40
                        is_voice = (vad >= vad_need and self.mic_level >= 0.03)

                        if is_voice:
                            self.last_activity_ts = now
                            if not self._in_speech:
                                self._in_speech = True
                                self._speech_start_ts = now
                                self._utterance = list(self._preroll)
                                log.info("Speech detected (vad=%.2f rms=%.3f)", vad, self.mic_level)
                            else:
                                self._utterance.append(samples.copy())
                            self._last_speech_ts = now
                            if now - self._speech_start_ts >= 18.0:
                                full_pcm = np.concatenate(self._utterance)
                                self._reset_speech()
                                self._turn_task = asyncio.create_task(self.handle_utterance(full_pcm))
                        elif self._in_speech:
                            self._utterance.append(samples.copy())
                            pause = now - self._last_speech_ts
                            dur = now - self._speech_start_ts
                            # Natural 1.15s pause so mid-sentence breaths never chop inputs!
                            if pause >= 1.15 and dur >= 0.35:
                                full_pcm = np.concatenate(self._utterance)
                                self._reset_speech()
                                self._turn_task = asyncio.create_task(self.handle_utterance(full_pcm))
                            elif pause >= 1.15:
                                self._reset_speech()

                    elif self.state == "SPEAKING":
                        if self._closing:
                            continue
                        # With PipeWire WebRTC AEC3 active, speaker echo is canceled out (~0.00-0.05 VAD),
                        # while human double-talk hits ~0.28-0.85 -> instant 160ms barge-in!
                        self._preroll.append(samples.copy())
                        vad = float(self.oww.vad.predict(samples))
                        vad_thresh = 0.28 if self.aec_active else 0.50
                        min_rms = 0.04 if self.aec_active else 0.16
                        if vad >= vad_thresh and self.mic_level >= min_rms:
                            self._barge_in_frames += 1
                            if self._barge_in_frames >= 2:
                                log.info("Barge-in! Interrupting J.A.R.V.I.S. (vad=%.2f rms=%.2f aec=%s)", vad, self.mic_level, self.aec_active)
                                self.tts.stop()
                                if self._tts_worker_task and not self._tts_worker_task.done():
                                    self._tts_worker_task.cancel()
                                self.state = "LISTENING"
                                self._in_speech = True
                                self._speech_start_ts = now
                                self._last_speech_ts = now
                                self._utterance = list(self._preroll)
                                self._barge_in_frames = 0
                        else:
                            self._barge_in_frames = max(0, self._barge_in_frames - 1)

                    elif self.state == "STANDBY":
                        if now >= self.wake_cooldown_until:
                            # 1) Primary: "Hey Jarvis" via openWakeWord (AEC-clean!)
                            pred = self.oww.predict(samples)
                            score = float(pred.get(ww_key, 0.0))
                            self.last_wake_score = score
                            if score >= thresh:
                                log.info("Wake-word detected! score=%.3f", score)
                                self.oww.reset()
                                self._reset_speech()
                                asyncio.create_task(self.wake(source=f"hey_jarvis({score:.2f})"))
                                continue

                            # 2) Secondary: "Buongiorno/Ehi/Hey/Ciao Jarvis" + one-shot commands up to 4.5s
                            self._preroll.append(samples.copy())
                            vad = float(self.oww.vad.predict(samples))
                            if vad >= 0.48 and self.mic_level >= 0.04:
                                if not self._in_speech:
                                    self._in_speech = True
                                    self._speech_start_ts = now
                                    self._utterance = list(self._preroll)
                                else:
                                    self._utterance.append(samples.copy())
                                self._last_speech_ts = now
                                if now - self._speech_start_ts > 4.5:
                                    self._reset_speech()
                            elif self._in_speech:
                                self._utterance.append(samples.copy())
                                if now - self._last_speech_ts >= 0.42:
                                    dur = now - self._speech_start_ts
                                    if 0.50 <= dur <= 4.5:
                                        pcm = np.concatenate(self._utterance)
                                        asyncio.create_task(self._check_buongiorno(pcm))
                                    self._reset_speech()

            except asyncio.IncompleteReadError:
                log.warning("Mic stream ended; restarting in 2s...")
            except Exception as e:
                log.warning("Mic loop error: %s", e)
            finally:
                if self._mic_proc and self._mic_proc.returncode is None:
                    self._mic_proc.terminate()
            await asyncio.sleep(2.0)

    async def sink_monitor_loop(self) -> None:
        frame_bytes = 640 * 2  # 40ms @ 16kHz
        while self.running:
            mon_dev = "jarvis_aec_sink.monitor" if has_pipewire_node("jarvis_aec_sink.monitor", "sources") else "@DEFAULT_MONITOR@"
            try:
                self._mon_proc = await asyncio.create_subprocess_exec(
                    "parec",
                    f"--device={mon_dev}",
                    "--format=s16le",
                    "--rate=16000",
                    "--channels=1",
                    "--latency-msec=40",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                assert self._mon_proc.stdout is not None
                while self.running:
                    buf = await self._mon_proc.stdout.readexactly(frame_bytes)
                    samples = remove_dc(np.frombuffer(buf, dtype=np.int16))
                    rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 5000.0
                    self.tts_level = min(1.0, rms)
                    if self.state == "SPEAKING":
                        self.last_activity_ts = time.monotonic()
                        self._update_bands(samples)
            except Exception:
                pass
            finally:
                if self._mon_proc and self._mon_proc.returncode is None:
                    self._mon_proc.terminate()
            await asyncio.sleep(2.0)

    def _update_bands(self, samples: np.ndarray) -> None:
        if len(samples) < 256:
            return
        win = samples.astype(np.float32) * np.hanning(len(samples))
        fft = np.abs(np.fft.rfft(win))
        n_bins = len(fft)
        lo = max(1, int(n_bins * 0.02))
        hi = max(lo + 24, int(n_bins * 0.55))
        chunks = np.array_split(fft[lo:hi], 24)
        new_bands = []
        for idx, ch in enumerate(chunks):
            val = min(1.0, float(np.mean(ch)) / 36000.0)
            new_bands.append(self.bands[idx] * 0.42 + val * 0.58)
        self.bands = new_bands

    async def watchdog_loop(self) -> None:
        timeout = float(self.cfg["silence_timeout_sec"])
        while self.running:
            now = time.monotonic()
            if self.state == "LISTENING":
                if not self._in_speech and not self.user_typing:
                    elapsed = now - self.last_activity_ts
                    self.silence_remaining = max(0.0, timeout - elapsed)
                    if elapsed >= timeout:
                        await self.standby(reason="silence_timeout", close_window=False, speak_goodbye=False)
                else:
                    self.last_activity_ts = now
                    self.silence_remaining = timeout
            elif self.state in ("THINKING", "SPEAKING"):
                self.last_activity_ts = now
                self.silence_remaining = timeout
                if self.state == "THINKING":
                    self.bands = [b * 0.86 for b in self.bands]
            else:
                self.bands = [b * 0.85 for b in self.bands]
                self.silence_remaining = timeout
            await asyncio.sleep(0.1)

    async def telemetry_loop(self) -> None:
        tick = 0
        while self.running:
            self.cpu_pct, self.ram_pct = read_cpu_ram()
            self.dock_connected = is_dock_connected(self.cfg["dock_usb_id"])
            if tick % 8 == 0:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "ping", "-c", "1", "-W", "1", os.environ.get("HOMELAB_HOST", "homelab"),
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    rc = await asyncio.wait_for(proc.wait(), timeout=2.0)
                    self.homelab_online = rc == 0
                except Exception:
                    self.homelab_online = False
            tick += 1
            await asyncio.sleep(2.0)

    async def broadcast_loop(self) -> None:
        while self.running:
            if self.ws_clients:
                msg = json.dumps(self.build_payload())
                dead = set()
                for ws in list(self.ws_clients):
                    try:
                        await ws.send(msg)
                    except Exception:
                        dead.add(ws)
                self.ws_clients -= dead
            await asyncio.sleep(0.04)

    async def ws_handler(self, websocket: Any) -> None:
        self.ws_clients.add(websocket)
        try:
            await websocket.send(json.dumps(self.build_payload()))
            async for raw in websocket:
                try:
                    req = json.loads(raw)
                except Exception:
                    continue
                cmd = req.get("cmd")
                if cmd == "wake":
                    asyncio.create_task(self.wake(source="ws_cmd"))
                    await websocket.send(json.dumps({"ok": True, "state": "SPEAKING"}))
                elif cmd == "standby":
                    asyncio.create_task(self.standby(reason="ws_cmd", close_window=True, speak_goodbye=False))
                    await websocket.send(json.dumps({"ok": True, "state": "STANDBY"}))
                elif cmd == "toggle":
                    nxt = "STANDBY" if (self.state != "STANDBY" or self.is_hud_open()) else "SPEAKING"
                    asyncio.create_task(self.toggle())
                    await websocket.send(json.dumps({"ok": True, "state": nxt}))
                elif cmd == "text_prompt":
                    txt = str(req.get("text") or "").strip()
                    muted = bool(req.get("muted", True))
                    if txt:
                        log.info("Manual HUD text prompt (muted=%s): %r", muted, txt)
                        self.user_typing = False
                        self.tts.stop()
                        if self._tts_worker_task and not self._tts_worker_task.done():
                            self._tts_worker_task.cancel()
                        if self._turn_task and not self._turn_task.done():
                            self._turn_task.cancel()
                        self.last_activity_ts = time.monotonic()
                        self.ensure_hud_running()
                        self._turn_task = asyncio.create_task(self.handle_text_command(txt, muted=muted))
                    await websocket.send(json.dumps({"ok": True}))
                elif cmd == "typing":
                    self.user_typing = bool(req.get("active", False))
                    if self.user_typing:
                        self.last_activity_ts = time.monotonic()
                elif cmd == "close_terminal":
                    self.clear_terminal_panel()
                    await websocket.send(json.dumps({"ok": True}))
                elif cmd == "reload_commands":
                    n = self.playbook.load()
                    asyncio.create_task(self.playbook.warm_cache(self.tts))
                    await websocket.send(json.dumps({"ok": True, "commands": n}))
                elif cmd == "status":
                    await websocket.send(json.dumps(self.build_payload()))
        except websockets.ConnectionClosed:
            pass
        finally:
            self.ws_clients.discard(websocket)

    async def run(self) -> None:
        self.close_hud()
        # Pre-cache Level-0 commands.yaml WAVs in background so fixed commands speak in 0.01s!
        asyncio.create_task(self.playbook.warm_cache(self.tts))
        # AGY now boots lazily ONLY if ask_agy is called (saves ~600MB RAM & starts in <1s!)

        server = await websockets.serve(
            self.ws_handler,
            self.cfg["ws_host"],
            int(self.cfg["ws_port"]),
        )
        log.info(
            "J.A.R.V.I.S. 3.0 (v7) online | AEC=%s | BRAIN=%s | STT=%s | TTS=%s",
            self.aec_active,
            self.brain.model if load_groq_key() else "AGY",
            self.stt.backend_name,
            self.tts.engine,
        )

        tasks = [
            asyncio.create_task(self.mic_loop()),
            asyncio.create_task(self.sink_monitor_loop()),
            asyncio.create_task(self.watchdog_loop()),
            asyncio.create_task(self.telemetry_loop()),
            asyncio.create_task(self.broadcast_loop()),
        ]

        stop_evt = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop_evt.set)

        await stop_evt.wait()
        log.info("Shutting down J.A.R.V.I.S. 2.0...")
        self.running = False
        for t in tasks:
            t.cancel()
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
        self.tts.stop()
        await self.brain.close()
        await self.stt.close()
        await self.agy.shutdown()
        server.close()
        await server.wait_closed()
        self.close_hud()
        log.info("Shutdown complete.")


async def run_wake_test(cfg: dict[str, Any]) -> None:
    mdir = Path(openwakeword.__file__).parent / "resources" / "models"
    model_path = mdir / f"{cfg['wake_word']}.onnx"
    oww = OWWModel(wakeword_model_paths=[str(model_path)], vad_threshold=0.35)
    ww_key = cfg["wake_word"]
    thresh = float(cfg["wake_threshold"])
    dev_args = ["--device=jarvis_mic_aec"] if has_pipewire_node("jarvis_mic_aec", "sources") else []
    print(f"Ascolto wake-word '{ww_key}' (soglia {thresh}, AEC={bool(dev_args)}). Di' 'Hey Jarvis' — Ctrl+C per uscire.")
    proc = await asyncio.create_subprocess_exec(
        "parec", *dev_args, "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=40",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    try:
        while True:
            buf = await proc.stdout.readexactly(1280 * 2)
            samples = remove_dc(np.frombuffer(buf, dtype=np.int16))
            score = float(oww.predict(samples).get(ww_key, 0.0))
            if score >= 0.10:
                bar = "#" * int(score * 30)
                hit = "  <-- WAKE!" if score >= thresh else ""
                print(f"score={score:.3f} [{bar:<30}]{hit}", flush=True)
                if score >= thresh:
                    oww.reset()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        proc.terminate()


def main() -> None:
    parser = argparse.ArgumentParser(description="J.A.R.V.I.S. 2.0 Voice HUD Daemon")
    parser.add_argument("--test-wake", action="store_true", help="Test openWakeWord live on AEC mic")
    parser.add_argument("--no-hud", action="store_true", help="Do not auto-launch Quickshell HUD")
    args = parser.parse_args()

    cfg = load_config()
    if args.test_wake:
        asyncio.run(run_wake_test(cfg))
        return

    daemon = JarvisDaemon(cfg, launch_hud=not args.no_hud)
    asyncio.run(daemon.run())


if __name__ == "__main__":
    main()
