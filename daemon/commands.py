"""
J.A.R.V.I.S. 3.0 — Level-0 Deterministic Playbook Engine (`commands.yaml`)
- Loads user-editable ~/dotfiles/jarvis/commands.yaml
- Pre-caches every `say:` response as studio WAV (`DiegoNeural Stark FX`) -> 0.01s instant playback!
- Smart matcher: matches clean commands deterministically; automatically escalates to Groq 120B
  whenever the user adds extra parameters (e.g. "sul workspace 2", "e dimmi cosa vedi") or speaks freely.
"""

import asyncio
import glob
import hashlib
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml

log = logging.getLogger("jarvis.commands")

HOME = Path.home()
COMMANDS_YAML = HOME / "dotfiles/jarvis/commands.yaml"
CACHE_DIR = HOME / ".local/share/jarvis/sounds/cmd_cache"

# Words indicating extra dynamic intent/parameters that should go to Groq 120B instead of static Level-0
DYNAMIC_OVERRIDE_HINTS = (
    "workspace", "desktop", "display", "schermo", "monitor",
    "dimmi", "cosa vedi", "quanto", "quanti", "stato", "controlla",
    "perché", "come mai", "spiegami", "cerca", "notion",
)


def _norm(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^a-zàèéìòù0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


@dataclass
class CommandEntry:
    id: str
    phrases: list[str]
    say: str = ""
    exec_cmd: str = ""
    hypr_exec: str = ""
    workspace: Optional[int] = None
    serial_cmd: str = ""
    toast: str = ""
    wav_path: Optional[Path] = None


class CommandPlaybook:
    def __init__(self, yaml_path: Path = COMMANDS_YAML):
        self.yaml_path = yaml_path
        self.entries: list[CommandEntry] = []
        self._mtime: float = 0.0
        self.load()

    def load(self) -> int:
        if not self.yaml_path.exists():
            self.entries = []
            return 0
        try:
            data = yaml.safe_load(self.yaml_path.read_text(encoding="utf-8")) or {}
            raw_list = data.get("commands") or []
            parsed: list[CommandEntry] = []
            for item in raw_list:
                cid = str(item.get("id") or "").strip()
                phrases = [_norm(p) for p in (item.get("phrases") or []) if str(p).strip()]
                if not cid or not phrases:
                    continue
                parsed.append(
                    CommandEntry(
                        id=cid,
                        phrases=phrases,
                        say=str(item.get("say") or "").strip(),
                        exec_cmd=str(item.get("exec") or "").strip(),
                        hypr_exec=str(item.get("hypr_exec") or "").strip(),
                        workspace=item.get("workspace"),
                        serial_cmd=str(item.get("serial") or "").strip(),
                        toast=str(item.get("toast") or f"CMD // {cid.upper()}").strip(),
                    )
                )
            self.entries = parsed
            self._mtime = self.yaml_path.stat().st_mtime
            log.info("Loaded %d Level-0 commands from %s", len(self.entries), self.yaml_path.name)
            return len(self.entries)
        except Exception as e:
            log.warning("Failed to load %s: %s", self.yaml_path, e)
            return 0

    def reload_if_changed(self) -> bool:
        try:
            if self.yaml_path.exists() and self.yaml_path.stat().st_mtime != self._mtime:
                self.load()
                return True
        except Exception:
            pass
        return False

    async def warm_cache(self, tts: Any) -> None:
        """Pre-generates WAV files for all static `say:` phrases in commands.yaml."""
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        voice_sig = f"{tts.backend_label}:{tts.cfg.get('tts_voice','')}:{tts.cfg.get('tts_rate','')}:{tts.cfg.get('tts_pitch','')}:{tts.stark_fx}"
        built = 0
        for entry in self.entries:
            if not entry.say:
                continue
            h = hashlib.sha1(f"{voice_sig}|{entry.say}".encode("utf-8")).hexdigest()[:12]
            wav_file = CACHE_DIR / f"{entry.id}_{h}.wav"
            if not (wav_file.exists() and wav_file.stat().st_size > 2000):
                try:
                    wav_bytes = await tts.synthesize_wav(entry.say)
                    if wav_bytes:
                        wav_file.write_bytes(wav_bytes)
                        built += 1
                except Exception as e:
                    log.warning("Failed pre-caching WAV for %s: %s", entry.id, e)
                    continue
            entry.wav_path = wav_file
        log.info("Command WAV cache ready (%d newly synthesized, %d total)", built, len(self.entries))

    def match(self, user_text: str) -> Optional[CommandEntry]:
        """
        Matches clean Level-0 commands deterministically.
        Escalates to Groq 120B if user adds dynamic/parametric modifiers not present in the matched phrase.
        """
        self.reload_if_changed()
        clean = _norm(user_text)
        # Strip polite fillers from start/end ("per favore", "jarvis", "puoi", "mi")
        stripped = re.sub(r"^(?:ehi|hey|ciao|ok|jarvis|per favore|per piacere|dai|bene|allora|mi|puoi|potresti)\s+", "", clean)
        stripped = re.sub(r"\s+(?:per favore|per piacere|grazie|subito|ora|adesso)$", "", stripped).strip()

        best: Optional[tuple[int, CommandEntry]] = None
        for entry in self.entries:
            for p in entry.phrases:
                # 1. Exact match (with or without polite fillers)
                if clean == p or stripped == p:
                    return entry
                # 2. Substring match ONLY if no dynamic override word was added outside the phrase
                if p in stripped and len(stripped) <= len(p) + 14:
                    extra = stripped.replace(p, "").strip()
                    if any(h in extra for h in DYNAMIC_OVERRIDE_HINTS):
                        continue
                    score = len(p)
                    if best is None or score > best[0]:
                        best = (score, entry)
        return best[1] if best else None

    async def execute(self, entry: CommandEntry, cfg: dict[str, Any]) -> tuple[bool, Optional[str]]:
        """Executes a matched Level-0 command. Returns (ok, optional_error_speech)."""
        if entry.hypr_exec:
            if "JARVIS_TERM" in entry.hypr_exec:
                subprocess.run(["pkill", "-f", "kitty --title JARVIS_TERM"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                await asyncio.sleep(0.12)
            if entry.workspace:
                subprocess.Popen(
                    ["hyprctl", "dispatch", f"hl.dsp.workspace({int(entry.workspace)})"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            subprocess.Popen(
                ["hyprctl", "dispatch", f"hl.dsp.exec_cmd([[{entry.hypr_exec}]])"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, None

        if entry.exec_cmd:
            # Fire-and-forget for hyprctl/pactl/playerctl; await fast CLI commands like sysdock on/off
            if any(entry.exec_cmd.startswith(p) for p in ("hyprctl ", "pactl ", "playerctl ", "brightnessctl ", "powerprofilesctl ")):
                subprocess.Popen(["bash", "-c", entry.exec_cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True, None
            proc = await asyncio.create_subprocess_exec(
                "bash", "-c", entry.exec_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                await asyncio.wait_for(proc.communicate(), timeout=10.0)
                return (proc.returncode == 0), None
            except asyncio.TimeoutError:
                return False, "Il comando ci sta mettendo troppo tempo."

        if entry.serial_cmd:
            ports = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
            if not ports:
                return False, "Nessun Arduino collegato via USB al momento."
            port = ports[0]
            baud = int(cfg.get("arduino_baud", 115200))
            loop = asyncio.get_running_loop()

            def _ser() -> None:
                import serial
                with serial.Serial(port, baud, timeout=1.5) as ser:
                    ser.write((entry.serial_cmd + "\n").encode("utf-8"))
                    ser.flush()

            try:
                await loop.run_in_executor(None, _ser)
                return True, None
            except Exception as e:
                log.warning("Arduino serial error: %s", e)
                return False, "Errore di comunicazione seriale con Arduino."

        return True, None
