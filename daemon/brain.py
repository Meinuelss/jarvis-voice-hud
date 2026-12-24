"""
J.A.R.V.I.S. 3.0 — Ultra-Fast Groq Llama 3.3 70B Native Function-Calling Brain
- ~0.25-0.45s LLM inference on Groq LPU (same free GROQ_API_KEY used for Whisper!)
- Native JSON tool calling (zero brittle if/else keyword routing!)
- Direct sub-second local execution for Hyprland, dotfiles sys* scripts, Homelab SSH, Timers,
  Desktop/Media controls, Arduino Serial, DuckDuckGo Web Search, Google Calendar ICS
- Delegates seamlessly to persistent warm AGY (`ask_agy`) ONLY for Notion MCP / Notion Calendar / complex PC tasks!
"""

import asyncio
import datetime
import glob
import html
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import httpx

from local_rag import search_files as search_local_rag
from stt import load_groq_key, load_secret

log = logging.getLogger("jarvis.brain")

BIN = Path.home() / ".local/bin"
RULES_MD = Path.home() / "dotfiles/jarvis/rules.md"
MEMORY_JSON = Path.home() / ".config/jarvis/memory.json"
ROME_TZ = ZoneInfo("Europe/Rome")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

DEFAULT_SYSTEM_PROMPT = """Sei J.A.R.V.I.S., l'assistente vocale personale su ThinkPad Arch Linux + Hyprland di Manuel.
Rispondi SEMPRE e SOLO in italiano naturale e sintetico (1-2 frasi brevi, zero markdown)."""


def load_rules_prompt() -> str:
    """Hot-reloads ~/dotfiles/jarvis/rules.md so manual user edits take effect immediately."""
    try:
        if RULES_MD.exists():
            txt = RULES_MD.read_text(encoding="utf-8").strip()
            if txt:
                return txt
    except Exception as e:
        log.warning("Failed to read %s: %s", RULES_MD, e)
    return DEFAULT_SYSTEM_PROMPT


def load_memories() -> list[dict[str, str]]:
    if not MEMORY_JSON.exists():
        return []
    try:
        data = json.loads(MEMORY_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_memories(items: list[dict[str, str]]) -> None:
    import os
    MEMORY_JSON.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_JSON.write_text(json.dumps(items, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(MEMORY_JSON, 0o600)

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "open_terminal",
            "description": "Apre una finestra terminale Kitty dedicata su Hyprland (chiudendo automaticamente l'eventuale finestra terminale precedente di Jarvis), eseguendo opzionalmente un comando SENZA flag -w (es. syslab, sysdock, syshealth).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Comando opzionale da eseguire dentro kitty SENZA -w (es. 'syslab', 'sysdock', 'syshealth', 'sysmon')."},
                    "workspace": {"type": "integer", "description": "Numero workspace Hyprland (1=ThinkPad, 2=Philips centrale, 3=verticale sinistro)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Apre un'applicazione grafica su Hyprland.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app": {"type": "string", "enum": ["firefox", "chrome", "discord", "notion", "notion-calendar", "code"]},
                    "workspace": {"type": "integer", "description": "Numero workspace opzionale."},
                },
                "required": ["app"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_workspace",
            "description": "Cambia il workspace attivo di Hyprland.",
            "parameters": {
                "type": "object",
                "properties": {"workspace": {"type": "integer"}},
                "required": ["workspace"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_sys_script",
            "description": "Esegue uno script CLI di sistema di Manuel (~/.local/bin/sys*) per leggere lo stato o attivare/disattivare Docker.",
            "parameters": {
                "type": "object",
                "properties": {
                    "script": {
                        "type": "string",
                        "enum": ["syslab", "syshealth", "sysbat", "sysdock", "syspihole", "sysmem", "sysnet", "sysmon"],
                    },
                    "args": {"type": "string", "description": "Argomenti opzionali (es. 'on', 'off', 'up', 'down' per sysdock)."},
                    "ack_it": {"type": "string", "description": "Breve frase di conferma in italiano da dire subito mentre gira lo script (es. 'Certo, controllo subito l'homelab.')."},
                },
                "required": ["script"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "control_pc",
            "description": "Controlla volume audio, luminosità, riproduzione musicale o profilo energetico del ThinkPad.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "volume_up", "volume_down", "volume_mute",
                            "brightness_up", "brightness_down",
                            "media_toggle", "media_next", "media_prev",
                            "power_eco", "power_balanced", "power_performance",
                        ],
                    }
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "homelab_ssh",
            "description": "Esegue azioni amministrative via SSH sul Raspberry Pi 5 Homelab (riavvio Pi-hole, Syncthing o controllo rapido).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["restart_pihole", "restart_syncthing", "disk_and_uptime"]},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale in italiano."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_timer",
            "description": "Imposta, controlla o cancella un timer vocale con countdown sull'HUD.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["set", "status", "cancel"]},
                    "seconds": {"type": "integer", "description": "Durata in secondi (obbligatoria per action='set')."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_calendar",
            "description": "Legge gli eventi del calendario di Manuel (inclusi eventi ricorrenti) per una data specifica (oggi, domani, giovedì, ecc.) o un intervallo di giorni.",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "Data di inizio in formato YYYY-MM-DD (calcolata dalla data odierna)."},
                    "days": {"type": "integer", "description": "Numero di giorni da leggere (1 per un giorno solo, 7 per tutta la settimana). Default 1."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Subito, controllo il calendario.')."},
                },
                "required": ["start_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_calendar_event",
            "description": "Crea un nuovo evento sul Google Calendar principale. Controlla automaticamente eventuali sovrapposizioni su TUTTI i calendari (personale + condivisi): se c'è conflitto e force=false, NON crea nulla e restituisce i dettagli del conflitto così puoi chiedere conferma all'utente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Titolo breve dell'evento (es. 'Lezione IAM', 'Dentista')."},
                    "start_iso": {"type": "string", "description": "Data e ora inizio ISO locale YYYY-MM-DDTHH:MM:SS (es. '2026-12-18T16:00:00')."},
                    "duration_minutes": {"type": "integer", "description": "Durata in minuti (default 60)."},
                    "location": {"type": "string", "description": "Luogo/indirizzo nativo dell'evento (campo Location di Google Calendar, NON metterlo nella descrizione!)."},
                    "description": {"type": "string", "description": "Note o descrizione aggiuntiva opzionale."},
                    "reminder_minutes": {"type": "integer", "description": "Promemoria opzionale in minuti prima dell'evento (es. 15, 30, 60)."},
                    "recurrence_rrule": {"type": "string", "description": "Regola RFC5545 opzionale per eventi ricorrenti (es. 'RRULE:FREQ=WEEKLY;BYDAY=MO,WE', 'RRULE:FREQ=WEEKLY;COUNT=10', 'RRULE:FREQ=DAILY;UNTIL=20270131T235959Z', 'RRULE:FREQ=MONTHLY')."},
                    "force": {"type": "boolean", "description": "Imposta true SOLO se l'utente ha già confermato esplicitamente di voler creare l'evento nonostante la sovrapposizione."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Controllo il calendario e aggiungo l'evento.')."},
                },
                "required": ["title", "start_iso"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_calendar_event",
            "description": "Elimina un evento singolo oppure un'intera serie ricorrente dal Google Calendar principale di Manuel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Data dell'evento (o data di partenza ricerca per serie ricorrenti) in formato YYYY-MM-DD."},
                    "title_query": {"type": "string", "description": "Parola chiave del titolo dell'evento da eliminare (es. 'IAM', 'Dentista')."},
                    "delete_series": {"type": "boolean", "description": "False (default) elimina SOLO la singola occorrenza della data; True elimina TUTTA la serie ricorrente."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Subito, elimino l'evento.')."},
                },
                "required": ["date", "title_query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_calendar_event",
            "description": "Modifica o sposta un evento esistente sul Google Calendar principale (orario, durata, titolo, luogo, descrizione o promemoria). Controlla eventuali sovrapposizioni se cambia l'orario.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Data attuale dell'evento da modificare/spostare (YYYY-MM-DD)."},
                    "title_query": {"type": "string", "description": "Parola chiave del titolo dell'evento da trovare."},
                    "new_start_iso": {"type": "string", "description": "Nuova data/ora inizio ISO locale YYYY-MM-DDTHH:MM:SS (opzionale se modifichi solo luogo/titolo/note)."},
                    "new_duration_minutes": {"type": "integer", "description": "Nuova durata opzionale in minuti."},
                    "new_title": {"type": "string", "description": "Nuovo titolo opzionale."},
                    "location": {"type": "string", "description": "Nuovo luogo/indirizzo nativo dell'evento."},
                    "description": {"type": "string", "description": "Nuove note/descrizione opzionali."},
                    "reminder_minutes": {"type": "integer", "description": "Promemoria opzionale in minuti prima."},
                    "force": {"type": "boolean", "description": "Imposta true solo se l'utente conferma di spostare nonostante sovrapposizioni."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Subito, aggiorno l'evento.')."},
                },
                "required": ["date", "title_query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_emails",
            "description": "Legge e riassume le email recenti da tutti gli account Gmail collegati di Manuel (personale + università), filtrabili per ore indietro, non lette, mittente/parola chiave o account specifico.",
            "parameters": {
                "type": "object",
                "properties": {
                    "hours_back": {"type": "integer", "description": "Filtra le mail arrivate nelle ultime N ore (es. 12 per 'durante la notte', 24 per 'oggi')."},
                    "unread_only": {"type": "boolean", "description": "Se true mostra solo le email non lette."},
                    "query": {"type": "string", "description": "Filtro opzionale mittente o argomento (es. 'Garetto', 'Amazon')."},
                    "account": {"type": "string", "description": "Opzionale: 'all' (default), 'personale', oppure il nome dell'account secondario (es. 'uni')."},
                    "include_promotions": {"type": "boolean", "description": "Default false (esclude promozioni/social)."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Subito, controllo le email.')."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_email",
            "description": "Prepara e invia un'email via Gmail dall'account personale o universitario. SICUREZZA: al primo turno chiama SEMPRE con confirmed=false per mostrare l'anteprima e chiedere conferma; chiama confirmed=true SOLO dopo conferma esplicita dell'utente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Indirizzo email del destinatario."},
                    "subject": {"type": "string", "description": "Oggetto dell'email."},
                    "body": {"type": "string", "description": "Testo completo dell'email in italiano chiaro."},
                    "account": {"type": "string", "description": "Account mittente: 'personale' (default) oppure nome account secondario (es. 'uni')."},
                    "confirmed": {"type": "boolean", "description": "False (default) = mostra anteprima e chiedi conferma SENZA inviare. True = invia davvero (SOLO dopo conferma esplicita)."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale."},
                },
                "required": ["to", "subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Esegue una ricerca rapida sul web (notizie, meteo, informazioni aggiornate).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Subito, cerco sul web.')."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "arduino_serial",
            "description": "Invia un comando seriale a un Arduino o ESP32 collegato via USB (/dev/ttyACM* o /dev/ttyUSB*).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Comando seriale (es. LED_ON, LED_OFF, STATUS, TEMP)."}
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Salva un'informazione, preferenza, scadenza o nota nella memoria persistente a lungo termine di Jarvis (sopravvive ai riavvii).",
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "Fatto chiaro e conciso da ricordare (es. 'Esame di Architettura delle Reti il 22 gennaio')."},
                    "category": {"type": "string", "description": "Categoria breve opzionale (es. uni, sport, pc, arduino, personale)."},
                },
                "required": ["fact"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget_memory",
            "description": "Rimuove dalla memoria persistente le voci che corrispondono alla parola chiave o argomento richiesto dall'utente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Parola chiave o descrizione del ricordo da cancellare."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_local_files",
            "description": "Cerca concetti, argomenti o parole chiave nei PDF, slide e appunti locali di Manuel (es. ~/Uni, ~/progetti, ~/dotfiles), estraendo gli estratti più rilevanti con nome file e numero di pagina.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Argomento o parole chiave da cercare (es. 'problema di Kelly congestione', 'TCP BBR')."},
                    "scope": {"type": "string", "enum": ["uni", "progetti", "dotfiles", "all"], "description": "Cartella in cui cercare (default 'uni')."},
                    "open_top": {"type": "boolean", "description": "Se true apre anche il miglior file/PDF trovato con xdg-open."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Certo, cerco subito nei tuoi appunti.')."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "morning_briefing",
            "description": "Genera il briefing completo della giornata in un solo colpo: meteo locale, impegni di oggi (tutti i calendari), email recenti multi-account e stato del Raspberry Pi Homelab.",
            "parameters": {
                "type": "object",
                "properties": {
                    "hours_back": {"type": "integer", "description": "Ore indietro per le email recenti (default 14)."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Buongiorno, preparo subito il briefing della giornata.')."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_agy",
            "description": "Delega ad AGY (Gemini 4 Neon High, con MCP Notion e accesso completo ai file/codice/terminale del PC) per TUTTI i lavori seri: coding, debugging, progetti, modifiche a file, architettura software, analisi profonde o operazioni su Notion.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Richiesta chiara da girare ad AGY."},
                    "ack_it": {"type": "string", "description": "Breve conferma vocale (es. 'Certo, controllo su Notion.')."},
                },
                "required": ["task"],
            },
        },
    },
]


async def _run_proc(cmd: list[str], timeout: float = 10.0, on_line: Optional[Callable[[str], None]] = None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout is not None
    lines: list[str] = []

    async def _read() -> None:
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            clean = ANSI_RE.sub("", raw.decode("utf-8", errors="replace")).rstrip("\r\n")
            lines.append(clean)
            if on_line:
                on_line(clean)
        await proc.wait()

    try:
        await asyncio.wait_for(_read(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        lines.append(f"[timeout after {timeout:.0f}s]")
    return proc.returncode or 0, "\n".join(lines).strip()


def _hypr_exec(cmd_str: str, workspace: Optional[int] = None) -> None:
    if workspace:
        subprocess.Popen(["hyprctl", "dispatch", f"hl.dsp.workspace({workspace})"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.Popen(["hyprctl", "dispatch", f"hl.dsp.exec_cmd([[{cmd_str}]])"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class GroqBrain:
    """Fast (~0.3s) Groq Llama 3.3 70B conversational brain with native tool calling."""

    def __init__(self, cfg: dict[str, Any], daemon: Any):
        self.cfg = cfg
        self.daemon = daemon
        self.model = cfg.get("groq_model", "qwen/qwen3.8-27b")
        self.fallback_models = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]
        self._model_cooldown: dict[str, float] = {}
        self.history: list[dict[str, Any]] = []
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=3.0))
        self._ics_cache_text: str = ""
        self._ics_cache_ts: float = 0.0
        self._pending_email: Optional[dict[str, Any]] = None

    def _system_msg(self) -> dict[str, str]:
        now_it = datetime.datetime.now(ROME_TZ)
        days_it = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
        stamp = f"{days_it[now_it.weekday()]} {now_it.strftime('%d/%m/%Y %H:%M')} (Europe/Rome)"
        rules_text = load_rules_prompt()
        mems = load_memories()
        mem_block = ""
        if mems:
            lines = [f"- [{m.get('category', 'nota')}] {m.get('fact', '')}" for m in mems[-40:]]
            mem_block = "\n\n## Memoria Persistente di Manuel\n" + "\n".join(lines)
        return {
            "role": "system",
            "content": f"{rules_text}{mem_block}\n\nData e ora attuale in Italia: {stamp}.",
        }

    async def _call_groq(self, messages: list[dict[str, Any]], use_tools: bool = True, max_tokens: int = 1024) -> dict[str, Any]:
        key = load_groq_key()
        if not key:
            raise RuntimeError("GROQ_API_KEY not configured")
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

        # Ordered unique candidate list starting with configured primary model
        candidates: list[str] = []
        for m in [self.model, *self.fallback_models]:
            if m and m not in candidates:
                candidates.append(m)

        now = time.monotonic()
        active_list = [m for m in candidates if now >= self._model_cooldown.get(m, 0.0)] or candidates

        for mdl in active_list:
            body: dict[str, Any] = {
                "model": mdl,
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": max_tokens,
            }
            if use_tools:
                body["tools"] = TOOLS_SCHEMA
                body["tool_choice"] = "auto"
            resp = await self._http.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=body)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 429:
                self._model_cooldown[mdl] = time.monotonic() + 60.0
                log.warning("Groq 429 on %s — 60s cooldown, trying next model...", mdl)
                continue
            if resp.status_code in (400, 500, 503):
                log.warning("Groq HTTP %s on %s, trying next model... (%s)", resp.status_code, mdl, resp.text[:140])
                continue
            raise RuntimeError(f"Groq HTTP {resp.status_code}: {resp.text[:200]}")
        raise RuntimeError("Groq failed on all models")

    async def _exec_tool(self, name: str, args: dict[str, Any]) -> tuple[str, Optional[str]]:
        """Executes a tool call directly. Returns (tool_output_for_llm, optional_direct_spoken_override)."""
        ack = (args.get("ack_it") or "").strip()

        if name == "open_terminal":
            cmd = (args.get("command") or "").strip()
            ws = args.get("workspace")
            # Close any previous Jarvis-managed Kitty terminal cleanly before opening the new one
            subprocess.run(["pkill", "-f", "kitty --title JARVIS_TERM"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            await asyncio.sleep(0.12)
            full_cmd = f"kitty --title JARVIS_TERM -e zsh -ic '{cmd}; exec zsh'" if cmd else "kitty --title JARVIS_TERM"
            _hypr_exec(full_cmd, ws)
            self.daemon.set_toast(f"KITTY // {cmd.upper()[:18] or 'SHELL'}")
            self.daemon.open_terminal_panel(f"kitty :: {cmd or 'shell'}", f"$ {cmd or 'zsh'}\n[launched on workspace {ws or 'active'}]")
            return f"Terminale aperto con comando '{cmd or 'shell'}' (workspace={ws or 'corrente'}).", None

        if name == "open_app":
            app = args["app"]
            ws = args.get("workspace")
            cmd_map = {"firefox": "firefox", "chrome": "google-chrome-stable", "discord": "discord", "notion": "notion-app", "notion-calendar": "notion-calendar", "code": "code"}
            _hypr_exec(cmd_map[app], ws)
            self.daemon.set_toast(f"APP // {app.upper()}")
            return f"App {app} avviata (workspace={ws or 'corrente'}).", None

        if name == "switch_workspace":
            ws = int(args["workspace"])
            subprocess.Popen(["hyprctl", "dispatch", f"hl.dsp.workspace({ws})"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.daemon.set_toast(f"HYPR // WS {ws}")
            return f"Spostato sul workspace {ws}.", None

        if name == "control_pc":
            act = args["action"]
            cmds = {
                "volume_up": ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"],
                "volume_down": ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"],
                "volume_mute": ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"],
                "brightness_up": ["brightnessctl", "set", "+15%"],
                "brightness_down": ["brightnessctl", "set", "15%-"],
                "media_toggle": ["playerctl", "play-pause"],
                "media_next": ["playerctl", "next"],
                "media_prev": ["playerctl", "previous"],
                "power_eco": ["powerprofilesctl", "set", "power-saver"],
                "power_balanced": ["powerprofilesctl", "set", "balanced"],
                "power_performance": ["powerprofilesctl", "set", "performance"],
            }
            if act in cmds:
                subprocess.Popen(cmds[act], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.daemon.set_toast(f"PC // {act.upper()}")
                return f"Azione {act} eseguita.", None
            return "Azione non riconosciuta.", None

        if name == "manage_timer":
            act = args["action"]
            tp = self.daemon.timers_plugin
            if act == "cancel":
                if tp._task and not tp._task.done():
                    tp._task.cancel()
                tp.end_ts = 0.0
                self.daemon.set_toast("TIMER // OFF")
                return "Timer cancellato.", "Timer cancellato."
            if act == "status":
                rem = tp.remaining_seconds()
                if rem <= 0:
                    return "Nessun timer attivo.", "Non c'è nessun timer attivo."
                m, s = divmod(rem, 60)
                return f"Mancano {m} minuti e {s} secondi.", None
            secs = max(1, int(args.get("seconds", 60)))
            if tp._task and not tp._task.done():
                tp._task.cancel()
            tp.end_ts = time.monotonic() + secs
            tp._task = asyncio.create_task(tp._run_timer(secs, self.daemon))
            m, s = divmod(secs, 60)
            self.daemon.set_toast(f"TIMER // {m:02d}:{s:02d}")
            return f"Timer avviato per {secs} secondi.", None

        if name == "run_sys_script":
            script = args["script"]
            extra = (args.get("args") or "").split()
            # Watch mode (-w) is an infinite live loop -> always open in dedicated JARVIS_TERM Kitty window!
            if "-w" in extra or "--watch" in extra:
                return await self._exec_tool("open_terminal", {"command": " ".join([script, *extra])})
            default_acks = {
                "syslab": "Certo, controllo subito l'homelab.",
                "syshealth": "Subito, faccio il check-up del sistema.",
                "sysdock": "Certo, controllo Docker.",
                "sysbat": "Subito, controllo la batteria.",
                "syspihole": "Subito, controllo Pi-hole.",
                "sysmem": "Subito, controllo la memoria.",
                "sysnet": "Subito, verifico la rete.",
                "sysmon": "Subito, controllo i monitor.",
            }
            cmd_label = " ".join([script, *extra])
            self.daemon.active_tool = f"EXEC // {script.upper()}"
            self.daemon.set_toast(f"EXEC // {script.upper()}")
            self.daemon.open_terminal_panel(cmd_label, f"$ {cmd_label}")
            await self.daemon.say_ack(ack or default_acks.get(script, "Subito, eseguo."))
            rc, out = await _run_proc(
                [str(BIN / script), *extra],
                timeout=12.0,
                on_line=self.daemon.append_terminal_line,
            )
            self.daemon.append_terminal_line(f"[exit {rc}]")
            return f"Exit code {rc}.\n{out[:1600]}", None

        if name == "homelab_ssh":
            act = args["action"]
            self.daemon.active_tool = f"SSH // {act.upper()}"
            self.daemon.set_toast(f"HOMELAB // {act.upper()}")
            ssh_map = {
                "restart_pihole": "sudo systemctl restart pihole-FTL && echo OK",
                "restart_syncthing": "sudo systemctl restart syncthing@manu && echo OK",
                "disk_and_uptime": "uptime -p && df -h / | tail -1",
            }
            self.daemon.open_terminal_panel(f"ssh manu@homelab :: {act}", f"$ ssh manu@homelab '{ssh_map[act]}'")
            await self.daemon.say_ack(ack or "Subito, mi collego al Raspberry.")
            rc, out = await _run_proc(
                ["ssh", "-o", "ConnectTimeout=4", "manu@homelab", ssh_map[act]],
                timeout=10.0,
                on_line=self.daemon.append_terminal_line,
            )
            self.daemon.append_terminal_line(f"[exit {rc}]")
            return f"SSH exit {rc}: {out[:800]}", None

        if name == "read_calendar":
            tok_path = Path.home() / ".config/jarvis/gcal_token.json"
            ics_url = load_secret("GCAL_ICS_URL") or (self.cfg.get("gcal_ics_url") or "").strip()
            if not tok_path.exists() and not ics_url:
                return "Calendario non configurato. Chiedi all'utente di eseguire jarvis gcal-auth.", None
            self.daemon.active_tool = "CALENDAR // SYNC"
            self.daemon.set_toast("CALENDAR // ALL")
            await self.daemon.say_ack(ack or "Subito, controllo il calendario.")
            try:
                d0 = datetime.date.fromisoformat(args["start_date"])
                ndays = max(1, min(14, int(args.get("days") or 1)))
                d1 = d0 + datetime.timedelta(days=ndays)
                days_it = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]

                # Primary: Google Calendar API v3 across ALL personal + shared calendars (real-time!)
                if tok_path.exists():
                    def _fetch_all_gcal() -> Optional[list[str]]:
                        from google.auth.transport.requests import Request
                        from google.oauth2.credentials import Credentials
                        from googleapiclient.discovery import build

                        creds = Credentials.from_authorized_user_file(str(tok_path))
                        if not creds.scopes or "https://www.googleapis.com/auth/calendar" not in creds.scopes:
                            return None  # Old narrow scope -> fallback to ICS until user re-runs gcal-auth
                        if creds.expired and creds.refresh_token:
                            creds.refresh(Request())
                            tok_path.write_text(creds.to_json())

                        svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
                        t_min = datetime.datetime(d0.year, d0.month, d0.day, 0, 0, 0, tzinfo=ROME_TZ).isoformat()
                        t_max = datetime.datetime(d1.year, d1.month, d1.day, 0, 0, 0, tzinfo=ROME_TZ).isoformat()

                        cals = svc.calendarList().list().execute().get("items", [])
                        rows: list[tuple[str, str]] = []
                        for cal in cals:
                            cid = cal.get("id", "")
                            if not cid or cal.get("hidden"):
                                continue
                            # Skip automatic holiday / birthday noise calendars
                            if "#holiday@" in cid or "#contacts@" in cid:
                                continue
                            is_primary = bool(cal.get("primary"))
                            cal_name = (cal.get("summaryOverride") or cal.get("summary") or "").strip()
                            tag = "" if is_primary else f"[{cal_name}] "
                            try:
                                evs = svc.events().list(
                                    calendarId=cid,
                                    timeMin=t_min,
                                    timeMax=t_max,
                                    singleEvents=True,
                                    orderBy="startTime",
                                    maxResults=30,
                                ).execute().get("items", [])
                            except Exception as ce:
                                log.debug("Skipping calendar %s: %s", cid, ce)
                                continue
                            for ev in evs:
                                summary = (ev.get("summary") or "Evento senza titolo").strip()
                                st = ev.get("start") or {}
                                if "dateTime" in st:
                                    dt_loc = datetime.datetime.fromisoformat(st["dateTime"]).astimezone(ROME_TZ)
                                    sort_key = dt_loc.isoformat()
                                    day_lbl = f"{days_it[dt_loc.weekday()]} {dt_loc.strftime('%d/%m')} " if ndays > 1 else ""
                                    rows.append((sort_key, f"{day_lbl}alle {dt_loc.strftime('%H:%M')}: {tag}{summary}"))
                                elif "date" in st:
                                    ev_d = datetime.date.fromisoformat(st["date"])
                                    sort_key = f"{ev_d.isoformat()}T00:00:00"
                                    day_lbl = f"{days_it[ev_d.weekday()]} {ev_d.strftime('%d/%m')} " if ndays > 1 else ""
                                    rows.append((sort_key, f"{day_lbl}tutto il giorno: {tag}{summary}"))
                        rows.sort(key=lambda x: x[0])
                        return [r[1] for r in rows[:20]]

                    loop = asyncio.get_running_loop()
                    try:
                        api_items = await loop.run_in_executor(None, _fetch_all_gcal)
                    except Exception as oe:
                        log.warning("GCal OAuth failed (%s) — falling back to ICS", oe)
                        api_items = None
                    if api_items is not None:
                        if not api_items:
                            return f"Nessun evento nei tuoi calendari dal {d0.strftime('%d/%m/%Y')} ({ndays} giorni).", None
                        return f"Eventi trovati su tutti i calendari ({len(api_items)}):\n" + "\n".join(f"- {it}" for it in api_items), None

                # Fallback: private ICS feed (primary calendar only)
                if not ics_url:
                    return "Riesegui 'jarvis gcal-auth' per abilitare anche i calendari condivisi.", None
                now_ts = time.monotonic()
                if not self._ics_cache_text or (now_ts - self._ics_cache_ts) > 120.0:
                    resp = await self._http.get(ics_url)
                    if resp.status_code != 200:
                        return f"Errore HTTP {resp.status_code} leggendo il calendario.", None
                    self._ics_cache_text = resp.text
                    self._ics_cache_ts = now_ts

                def _parse() -> list[str]:
                    import icalendar
                    import recurring_ical_events
                    cal = icalendar.Calendar.from_ical(self._ics_cache_text)
                    evs = recurring_ical_events.of(cal).between(d0, d1)
                    rows: list[tuple[str, str]] = []
                    for ev in evs:
                        summary = str(ev.get("SUMMARY", "Evento senza titolo")).strip()
                        dtstart = ev.get("DTSTART").dt
                        if isinstance(dtstart, datetime.datetime):
                            dt_loc = dtstart.astimezone(ROME_TZ) if dtstart.tzinfo else dtstart.replace(tzinfo=ROME_TZ)
                            sort_key = dt_loc.isoformat()
                            day_lbl = f"{days_it[dt_loc.weekday()]} {dt_loc.strftime('%d/%m')} " if ndays > 1 else ""
                            rows.append((sort_key, f"{day_lbl}alle {dt_loc.strftime('%H:%M')}: {summary}"))
                        else:
                            sort_key = f"{dtstart.isoformat()}T00:00:00"
                            day_lbl = f"{days_it[dtstart.weekday()]} {dtstart.strftime('%d/%m')} " if ndays > 1 else ""
                            rows.append((sort_key, f"{day_lbl}tutto il giorno: {summary}"))
                    rows.sort(key=lambda x: x[0])
                    return [r[1] for r in rows[:15]]

                loop = asyncio.get_running_loop()
                items = await loop.run_in_executor(None, _parse)
                if not items:
                    return f"Nessun evento in calendario dal {d0.strftime('%d/%m/%Y')} ({ndays} giorni).", None
                return f"Eventi trovati ({len(items)}):\n" + "\n".join(f"- {it}" for it in items), None
            except Exception as e:
                log.warning("Calendar read error: %s", e)
                return f"Errore lettura calendario: {e}", None

        if name == "create_calendar_event":
            tok_path = Path.home() / ".config/jarvis/gcal_token.json"
            if not tok_path.exists():
                return (
                    "La scrittura sul calendario non è ancora autorizzata. "
                    "Di' all'utente di completare l'accesso OAuth con 'jarvis gcal-auth' una volta sola.",
                    None,
                )
            title = (args.get("title") or "Nuovo evento").strip()
            start_iso = args["start_iso"]
            dur_min = max(10, int(args.get("duration_minutes") or 60))
            location = (args.get("location") or "").strip()
            desc = (args.get("description") or "").strip()
            rem_min = args.get("reminder_minutes")
            rrule = (args.get("recurrence_rrule") or "").strip()
            if rrule and not rrule.upper().startswith("RRULE:"):
                rrule = "RRULE:" + rrule
            force = bool(args.get("force", False))
            self.daemon.active_tool = "CALENDAR // CHECK & CREATE"
            self.daemon.set_toast("CALENDAR // CHECK")
            await self.daemon.say_ack(ack or "Subito, controllo se l'orario è libero.")
            try:
                def _check_and_create() -> str:
                    from google.auth.transport.requests import Request
                    from google.oauth2.credentials import Credentials
                    from googleapiclient.discovery import build

                    creds = Credentials.from_authorized_user_file(str(tok_path))
                    if creds.expired and creds.refresh_token:
                        creds.refresh(Request())
                        tok_path.write_text(creds.to_json())
                    dt_start = datetime.datetime.fromisoformat(start_iso)
                    if dt_start.tzinfo is None:
                        dt_start = dt_start.replace(tzinfo=ROME_TZ)
                    dt_end = dt_start + datetime.timedelta(minutes=dur_min)

                    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)

                    # 1. Check ALL personal + shared calendars for overlaps unless force=True
                    if not force:
                        conflicts = self._find_gcal_conflicts(svc, dt_start, dt_end)
                        if conflicts:
                            c_str = "; ".join(conflicts)
                            return (
                                f"CONFLICT_DETECTED: nella fascia {dt_start.strftime('%d/%m %H:%M')}-{dt_end.strftime('%H:%M')} "
                                f"esistono già questi eventi: {c_str}. "
                                f"NON ho ancora creato '{title}'. Chiedi all'utente se vuole aggiungerlo comunque, "
                                f"spostarlo a un altro orario, oppure eliminare/spostare quello esistente."
                            )

                    body: dict[str, Any] = {
                        "summary": title,
                        "start": {"dateTime": dt_start.isoformat(), "timeZone": "Europe/Rome"},
                        "end": {"dateTime": dt_end.isoformat(), "timeZone": "Europe/Rome"},
                    }
                    if location:
                        body["location"] = location
                    if desc:
                        body["description"] = desc
                    if rem_min is not None:
                        body["reminders"] = {
                            "useDefault": False,
                            "overrides": [{"method": "popup", "minutes": max(0, int(rem_min))}],
                        }
                    if rrule:
                        body["recurrence"] = [rrule]
                    ev = svc.events().insert(calendarId="primary", body=body).execute()
                    self.daemon.set_toast("CALENDAR // +EVENT")
                    loc_txt = f" presso {location}" if location else ""
                    rec_txt = f" (ricorrente: {rrule})" if rrule else ""
                    return f"Evento '{ev.get('summary', title)}' creato per il {dt_start.strftime('%d/%m alle %H:%M')} ({dur_min} min){loc_txt}{rec_txt}."

                loop = asyncio.get_running_loop()
                msg = await loop.run_in_executor(None, _check_and_create)
                self._ics_cache_ts = 0.0
                return msg, None
            except Exception as e:
                log.warning("Calendar create error: %s", e)
                return f"Errore creazione evento su Google Calendar: {e}", None

        if name == "delete_calendar_event":
            tok_path = Path.home() / ".config/jarvis/gcal_token.json"
            if not tok_path.exists():
                return "Google Calendar non autorizzato. Esegui jarvis gcal-auth.", None
            date_str = args["date"]
            q = (args.get("title_query") or "").strip().lower()
            delete_series = bool(args.get("delete_series", False))
            self.daemon.active_tool = "CALENDAR // DELETE"
            self.daemon.set_toast("CALENDAR // -SERIES" if delete_series else "CALENDAR // -EVENT")
            await self.daemon.say_ack(ack or ("Subito, elimino tutta la serie ricorrente." if delete_series else "Subito, cerco ed elimino l'evento."))
            try:
                def _delete() -> str:
                    from google.auth.transport.requests import Request
                    from google.oauth2.credentials import Credentials
                    from googleapiclient.discovery import build

                    creds = Credentials.from_authorized_user_file(str(tok_path))
                    if creds.expired and creds.refresh_token:
                        creds.refresh(Request())
                        tok_path.write_text(creds.to_json())
                    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
                    d0 = datetime.date.fromisoformat(date_str)
                    span_days = 14 if delete_series else 1
                    d1 = d0 + datetime.timedelta(days=span_days)
                    t_min = datetime.datetime(d0.year, d0.month, d0.day, 0, 0, 0, tzinfo=ROME_TZ).isoformat()
                    t_max = datetime.datetime(d1.year, d1.month, d1.day, 0, 0, 0, tzinfo=ROME_TZ).isoformat()
                    evs = svc.events().list(
                        calendarId="primary", timeMin=t_min, timeMax=t_max, singleEvents=True, orderBy="startTime"
                    ).execute().get("items", [])
                    matches = [e for e in evs if q in (e.get("summary") or "").lower()]
                    if not matches:
                        return f"Nessun evento modificabile trovato dal {d0.strftime('%d/%m')} con '{q}' sul tuo calendario personale."
                    target = matches[0] if delete_series else matches[-1]
                    if delete_series and target.get("recurringEventId"):
                        master_id = target["recurringEventId"]
                        svc.events().delete(calendarId="primary", eventId=master_id).execute()
                        return f"Intera serie ricorrente '{target.get('summary')}' eliminata."
                    svc.events().delete(calendarId="primary", eventId=target["id"]).execute()
                    if delete_series:
                        return f"Evento '{target.get('summary')}' eliminato (non era ricorrente)."
                    return f"Evento '{target.get('summary')}' del {d0.strftime('%d/%m')} eliminato."

                loop = asyncio.get_running_loop()
                msg = await loop.run_in_executor(None, _delete)
                self._ics_cache_ts = 0.0
                return msg, None
            except Exception as e:
                log.warning("Calendar delete error: %s", e)
                return f"Errore eliminazione evento: {e}", None

        if name == "move_calendar_event":
            tok_path = Path.home() / ".config/jarvis/gcal_token.json"
            if not tok_path.exists():
                return "Google Calendar non autorizzato. Esegui jarvis gcal-auth.", None
            date_str = args["date"]
            q = (args.get("title_query") or "").strip().lower()
            new_start_iso = (args.get("new_start_iso") or "").strip()
            new_dur = args.get("new_duration_minutes")
            new_title = (args.get("new_title") or "").strip()
            location = (args.get("location") or "").strip()
            desc = (args.get("description") or "").strip()
            rem_min = args.get("reminder_minutes")
            rrule = (args.get("recurrence_rrule") or "").strip()
            if rrule and not rrule.upper().startswith("RRULE:"):
                rrule = "RRULE:" + rrule
            force = bool(args.get("force", False))
            self.daemon.active_tool = "CALENDAR // UPDATE"
            self.daemon.set_toast("CALENDAR // UPDATE")
            await self.daemon.say_ack(ack or "Subito, aggiorno l'evento.")
            try:
                def _move() -> str:
                    from google.auth.transport.requests import Request
                    from google.oauth2.credentials import Credentials
                    from googleapiclient.discovery import build

                    creds = Credentials.from_authorized_user_file(str(tok_path))
                    if creds.expired and creds.refresh_token:
                        creds.refresh(Request())
                        tok_path.write_text(creds.to_json())
                    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
                    d0 = datetime.date.fromisoformat(date_str)
                    t_min = datetime.datetime(d0.year, d0.month, d0.day, 0, 0, 0, tzinfo=ROME_TZ).isoformat()
                    t_max = datetime.datetime(d0.year, d0.month, d0.day, 23, 59, 59, tzinfo=ROME_TZ).isoformat()
                    evs = svc.events().list(
                        calendarId="primary", timeMin=t_min, timeMax=t_max, singleEvents=True, orderBy="startTime"
                    ).execute().get("items", [])
                    matches = [e for e in evs if q in (e.get("summary") or "").lower()]
                    if not matches:
                        return f"Nessun evento trovato il {d0.strftime('%d/%m')} con '{q}' sul tuo calendario personale."
                    target = matches[-1]
                    body: dict[str, Any] = {}

                    if new_start_iso or new_dur:
                        old_s = datetime.datetime.fromisoformat(target["start"]["dateTime"])
                        old_e = datetime.datetime.fromisoformat(target["end"]["dateTime"])
                        dur_min = int(new_dur) if new_dur else max(15, int((old_e - old_s).total_seconds() // 60))
                        dt_start = datetime.datetime.fromisoformat(new_start_iso) if new_start_iso else old_s
                        if dt_start.tzinfo is None:
                            dt_start = dt_start.replace(tzinfo=ROME_TZ)
                        dt_end = dt_start + datetime.timedelta(minutes=dur_min)

                        if not force:
                            conflicts = self._find_gcal_conflicts(svc, dt_start, dt_end, ignore_event_id=target["id"])
                            if conflicts:
                                return (
                                    f"CONFLICT_DETECTED: nel nuovo orario {dt_start.strftime('%d/%m %H:%M')}-{dt_end.strftime('%H:%M')} "
                                    f"ci sono già: {'; '.join(conflicts)}. Chiedi all'utente se spostarlo comunque o scegliere un altro orario."
                                )
                        body["start"] = {"dateTime": dt_start.isoformat(), "timeZone": "Europe/Rome"}
                        body["end"] = {"dateTime": dt_end.isoformat(), "timeZone": "Europe/Rome"}

                    if new_title:
                        body["summary"] = new_title
                    if location:
                        body["location"] = location
                    if desc:
                        body["description"] = desc
                    if rem_min is not None:
                        body["reminders"] = {
                            "useDefault": False,
                            "overrides": [{"method": "popup", "minutes": max(0, int(rem_min))}],
                        }

                    if not body:
                        return "Nessuna modifica specificata per l'evento."
                    ev = svc.events().patch(calendarId="primary", eventId=target["id"], body=body).execute()
                    return f"Evento '{ev.get('summary')}' aggiornato" + (f" (luogo: {location})" if location else "") + "."

                loop = asyncio.get_running_loop()
                msg = await loop.run_in_executor(None, _move)
                self._ics_cache_ts = 0.0
                return msg, None
            except Exception as e:
                log.warning("Calendar move error: %s", e)
                return f"Errore spostamento evento: {e}", None

        if name == "read_emails":
            accounts = self._list_gmail_tokens()
            if not accounts:
                return "Gmail non autorizzato. Chiedi all'utente di lanciare 'jarvis google-auth'.", None
            hours_back = args.get("hours_back")
            unread_only = bool(args.get("unread_only", False))
            query = (args.get("query") or "").strip()
            acc_filter = (args.get("account") or "all").strip().lower()
            include_promo = bool(args.get("include_promotions", False))
            self.daemon.active_tool = "GMAIL // INBOX"
            self.daemon.set_toast("GMAIL // READ")
            await self.daemon.say_ack(ack or "Subito, controllo le email.")
            try:
                def _fetch_gmail() -> str:
                    from email.utils import parsedate_to_datetime
                    from google.auth.transport.requests import Request
                    from google.oauth2.credentials import Credentials
                    from googleapiclient.discovery import build

                    selected = [
                        (lbl, tp) for lbl, tp in accounts
                        if acc_filter in ("all", "tutti", "") or acc_filter == lbl or acc_filter in lbl
                    ]
                    if not selected:
                        avail = ", ".join(lbl for lbl, _ in accounts)
                        return f"Account email '{acc_filter}' non trovato. Account collegati: {avail}."

                    q_parts = ["-in:spam", "-in:trash"]
                    if not include_promo and not query:
                        q_parts.append("-category:promotions")
                        q_parts.append("-category:social")
                    if unread_only:
                        q_parts.append("is:unread")
                    cutoff_dt = None
                    if hours_back:
                        hb = max(1, min(168, int(hours_back)))
                        cutoff_dt = datetime.datetime.now(ROME_TZ) - datetime.timedelta(hours=hb)
                        q_parts.append(f"after:{int(cutoff_dt.timestamp())}")
                    if query:
                        q_parts.append(query)
                    q_str = " ".join(q_parts)

                    rows: list[tuple[float, str]] = []
                    for lbl, tp in selected:
                        creds = Credentials.from_authorized_user_file(str(tp))
                        if not creds.scopes or "https://www.googleapis.com/auth/gmail.readonly" not in creds.scopes:
                            continue
                        if creds.expired and creds.refresh_token:
                            creds.refresh(Request())
                            tp.write_text(creds.to_json())
                        svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
                        res = svc.users().messages().list(userId="me", q=q_str, maxResults=8).execute()
                        tag = f"[{lbl.upper()}] " if len(accounts) > 1 else ""
                        for ref in (res.get("messages") or []):
                            m = svc.users().messages().get(
                                userId="me",
                                id=ref["id"],
                                format="metadata",
                                metadataHeaders=["From", "Subject", "Date"],
                            ).execute()
                            hdrs = {h["name"].lower(): h["value"] for h in (m.get("payload", {}).get("headers") or [])}
                            sender = hdrs.get("from", "Sconosciuto")
                            sender_clean = re.sub(r"\s*<[^>]+>", "", sender).strip().strip('"') or sender
                            subj = hdrs.get("subject", "(senza oggetto)").strip()
                            date_raw = hdrs.get("date", "")
                            t_lbl = ""
                            ts_sort = 0.0
                            try:
                                dt = parsedate_to_datetime(date_raw)
                                if dt.tzinfo is None:
                                    dt = dt.replace(tzinfo=ROME_TZ)
                                dt_loc = dt.astimezone(ROME_TZ)
                                if cutoff_dt and dt_loc < cutoff_dt:
                                    continue
                                ts_sort = dt_loc.timestamp()
                                t_lbl = dt_loc.strftime("%d/%m %H:%M")
                            except Exception:
                                pass
                            snippet = html.unescape(m.get("snippet") or "").strip()[:130]
                            unread_tag = "[NON LETTA] " if "UNREAD" in (m.get("labelIds") or []) else ""
                            rows.append((ts_sort, f"- {tag}{unread_tag}{t_lbl} | Da: {sender_clean} | Oggetto: {subj} | {snippet}"))

                    if not rows:
                        return "Nessuna email recente trovata con questi criteri."
                    rows.sort(key=lambda x: x[0], reverse=True)
                    lines = [r[1] for r in rows[:12]]
                    self.daemon.open_terminal_panel("gmail :: inbox", "\n".join(lines))
                    return f"Trovate {len(lines)} email:\n" + "\n".join(lines)

                loop = asyncio.get_running_loop()
                msg = await loop.run_in_executor(None, _fetch_gmail)
                return msg, None
            except Exception as e:
                log.warning("Gmail read error: %s", e)
                return f"Errore lettura Gmail: {e}", None

        if name == "send_email":
            to_addr = (args.get("to") or "").strip()
            subject = (args.get("subject") or "").strip()
            body_txt = (args.get("body") or "").strip()
            acc = (args.get("account") or "personale").strip().lower()
            confirmed = bool(args.get("confirmed", False))

            accounts = dict(self._list_gmail_tokens())
            if acc not in accounts:
                # Try partial match (e.g. "università" -> "uni")
                matched = next((k for k in accounts if k in acc or acc in k), None)
                acc = matched or ("personale" if "personale" in accounts else next(iter(accounts), ""))
            if not acc or acc not in accounts:
                msg = "Nessun account Gmail autorizzato. Esegui 'jarvis google-auth' o 'jarvis gmail-add uni'."
                return msg, msg

            tp = accounts[acc]
            # Fast local scope check BEFORE asking confirmation so the user knows immediately if auth is needed
            try:
                tok_data = json.loads(tp.read_text(encoding="utf-8"))
                tok_scopes = tok_data.get("scopes") or []
            except Exception:
                tok_scopes = []
            if "https://www.googleapis.com/auth/gmail.send" not in tok_scopes:
                self._pending_email = None
                fix_cmd = "jarvis google-auth" if acc == "personale" else f"jarvis gmail-add {acc}"
                msg = (
                    f"L'account {acc} ha solo il permesso di lettura email, non ancora quello di invio. "
                    f"Lancia una volta '{fix_cmd}' dal terminale per abilitare l'invio."
                )
                self.daemon.open_terminal_panel(f"gmail :: auth required ({acc})", f"$ {fix_cmd}\n\n[manca scope gmail.send]")
                self.daemon.set_toast("GMAIL // AUTH REQ")
                return msg, msg

            preview = (
                f"Account : {acc.upper()}\n"
                f"A       : {to_addr}\n"
                f"Oggetto : {subject}\n"
                f"────────────────────────────────────\n"
                f"{body_txt}"
            )
            self.daemon.open_terminal_panel(f"gmail :: {'send' if confirmed else 'preview'} ({acc})", preview)

            if not confirmed:
                self._pending_email = {
                    "account": acc,
                    "to": to_addr,
                    "subject": subject,
                    "body": body_txt,
                    "ts": time.monotonic(),
                }
                self.daemon.set_toast("GMAIL // CONFERMA?")
                spoken = (
                    f"Ho preparato l'email dall'account {acc} per {to_addr} "
                    f"con oggetto {subject}. Trovi l'anteprima qui sotto: confermi l'invio?"
                )
                return f"CONFIRMATION_REQUIRED:\n{preview}", spoken

            self._pending_email = None
            self.daemon.active_tool = f"GMAIL // SENDING ({acc.upper()})"
            self.daemon.set_toast("GMAIL // SENDING")
            await self.daemon.say_ack(ack or "Subito, invio l'email.")
            try:
                def _send() -> str:
                    import base64
                    from email.mime.text import MIMEText
                    from google.auth.transport.requests import Request
                    from google.oauth2.credentials import Credentials
                    from googleapiclient.discovery import build

                    creds = Credentials.from_authorized_user_file(str(tp))
                    if not creds.scopes or "https://www.googleapis.com/auth/gmail.send" not in creds.scopes:
                        fix_cmd = "jarvis google-auth" if acc == "personale" else f"jarvis gmail-add {acc}"
                        return f"L'account '{acc}' non ha ancora il permesso di invio email. Esegui '{fix_cmd}'."
                    if creds.expired and creds.refresh_token:
                        creds.refresh(Request())
                        tp.write_text(creds.to_json())
                    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
                    mime = MIMEText(body_txt, "plain", "utf-8")
                    mime["to"] = to_addr
                    mime["subject"] = subject
                    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")
                    svc.users().messages().send(userId="me", body={"raw": raw}).execute()
                    self.daemon.append_terminal_line("\n[INVIATA CON SUCCESSO ✓]")
                    self.daemon.set_toast("GMAIL // SENT ✓")
                    return f"Email inviata con successo da {acc} a {to_addr} con oggetto '{subject}'."

                loop = asyncio.get_running_loop()
                msg = await loop.run_in_executor(None, _send)
                return msg, msg
            except Exception as e:
                log.warning("Gmail send error: %s", e)
                err_msg = f"Errore durante l'invio dell'email: {e}"
                return err_msg, err_msg

        if name == "web_search":
            q = args["query"]
            self.daemon.active_tool = f"WEB // {q[:32].upper()}"
            self.daemon.set_toast("WEB // SEARCH")
            await self.daemon.say_ack(ack or "Subito, cerco sul web.")
            try:
                resp = await self._http.get(
                    "https://html.duckduckgo.com/html/",
                    params={"q": q, "kl": "it-it"},
                    headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/130.0"},
                )
                snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', resp.text, re.S)
                clean_snips = [html.unescape(re.sub(r"<[^>]+>", "", s)).strip() for s in snippets[:4]]
                return "\n".join(clean_snips) if clean_snips else "Nessun risultato trovato.", None
            except Exception as e:
                return f"Ricerca web fallita: {e}", None

        if name == "arduino_serial":
            cmd = args["command"]
            ports = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
            if not ports:
                self.daemon.set_toast("ARDUINO // OFFLINE")
                return "Nessun Arduino o ESP32 collegato sulle porte USB.", None
            port = ports[0]
            baud = int(self.cfg.get("arduino_baud", 115200))
            self.daemon.set_toast(f"ARDUINO // {port}")
            self.daemon.open_terminal_panel(f"serial {port} @ {baud}", f"> TX: {cmd}")
            loop = asyncio.get_running_loop()

            def _ser() -> str:
                import serial
                with serial.Serial(port, baud, timeout=2.0) as ser:
                    ser.reset_input_buffer()
                    ser.write((cmd.strip() + "\n").encode("utf-8"))
                    ser.flush()
                    return ser.readline().decode("utf-8", errors="replace").strip()

            resp = await loop.run_in_executor(None, _ser)
            self.daemon.append_terminal_line(f"< RX: {resp or '(ok)'}")
            return f"Arduino ({port}) risposta: {resp or 'comando inviato.'}", None

        if name == "save_memory":
            fact = (args.get("fact") or "").strip()
            cat = (args.get("category") or "generale").strip().lower()
            if not fact:
                return "Nessun testo da memorizzare.", None
            items = load_memories()
            # Deduplicate exact/near-exact facts
            low_f = fact.lower()
            items = [m for m in items if m.get("fact", "").strip().lower() != low_f]
            items.append({
                "fact": fact,
                "category": cat,
                "saved_at": datetime.datetime.now(ROME_TZ).strftime("%Y-%m-%d %H:%M"),
            })
            save_memories(items[-100:])
            self.daemon.set_toast(f"MEMORY // +{cat.upper()}")
            return f"Salvato in memoria persistente ({cat}): {fact}", None

        if name == "forget_memory":
            q = (args.get("query") or "").strip().lower()
            items = load_memories()
            tokens = [t for t in re.split(r"\s+", q) if len(t) >= 3]
            kept = []
            removed = []
            for m in items:
                blob = f"{m.get('category','')} {m.get('fact','')}".lower()
                if q and (q in blob or (tokens and all(t in blob for t in tokens))):
                    removed.append(m.get("fact", ""))
                else:
                    kept.append(m)
            if removed:
                save_memories(kept)
                self.daemon.set_toast(f"MEMORY // -{len(removed)}")
                return f"Rimossi {len(removed)} ricordi: {'; '.join(removed)}", None
            return f"Nessun ricordo trovato corrispondente a '{q}'.", None

        if name == "search_local_files":
            q = (args.get("query") or "").strip()
            scope = (args.get("scope") or "uni").strip().lower()
            open_top = bool(args.get("open_top", False))
            if not q:
                return "Specifica cosa cercare nei file.", None
            self.daemon.active_tool = f"FILES // {scope.upper()}"
            self.daemon.set_toast(f"FILES // {scope.upper()}")
            self.daemon.open_terminal_panel(f"files ({scope}) :: {q}", f"Ricerca in ~/{scope} per: {q} ...")
            await self.daemon.say_ack(ack or "Subito, cerco nei tuoi documenti.")
            loop = asyncio.get_running_loop()
            res = await loop.run_in_executor(None, lambda: search_local_rag(q, scope=scope, max_results=4))
            matches = res.get("matches") or []
            if not matches:
                self.daemon.append_terminal_line("[nessun risultato trovato]")
                return f"Nessun file trovato in {scope} per '{q}' (scansionati {res.get('scanned', 0)} file).", None
            hud_lines = [f"Trovati {len(matches)} file (su {res.get('scanned', 0)}):"]
            llm_blocks = []
            for idx, m in enumerate(matches, 1):
                pg = f" [p.{m['page']}]" if m.get("page") else ""
                hud_lines.append(f"{idx}. {m['rel']}{pg}")
                llm_blocks.append(f"[{idx}] {m['rel']}{pg}:\n{m.get('snippet', '')}")
            if open_top:
                subprocess.Popen(["xdg-open", matches[0]["path"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                hud_lines.append(f"\n[APERTO] {matches[0]['rel']}")
            self.daemon.open_terminal_panel(f"files ({scope}) :: {q}", "\n".join(hud_lines))
            return "Risultati trovati nei file locali:\n\n" + "\n\n".join(llm_blocks), None

        if name == "morning_briefing":
            hb = max(1, min(72, int(args.get("hours_back") or 14)))
            self.daemon.active_tool = "BRIEFING // SYNC"
            self.daemon.set_toast("BRIEFING // LIVE")
            self.daemon.open_terminal_panel("briefing :: giornata", "Raccolta meteo, calendario, email e homelab...")
            await self.daemon.say_ack(ack or "Buongiorno, preparo subito il briefing della giornata.")

            today_iso = datetime.datetime.now(ROME_TZ).strftime("%Y-%m-%d")

            async def _get_weather() -> str:
                try:
                    r = await self._http.get(
                        "https://api.open-meteo.com/v1/forecast",
                        params={
                            "latitude": 45.0703,
                            "longitude": 7.6869,
                            "current": "temperature_2m,weather_code",
                            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                            "timezone": "Europe/Rome",
                            "forecast_days": 1,
                        },
                        timeout=4.0,
                    )
                    if r.status_code != 200:
                        return "Meteo non disponibile."
                    d = r.json()
                    cur = d.get("current") or {}
                    daily = d.get("daily") or {}
                    wmo = int(cur.get("weather_code") or 0)
                    desc_map = {
                        0: "sereno", 1: "prevalentemente sereno", 2: "parzialmente nuvoloso", 3: "coperto",
                        45: "nebbia", 48: "nebbia", 51: "pioggerella", 53: "pioggerella", 55: "pioggia leggera",
                        61: "pioggia debole", 63: "pioggia", 65: "pioggia forte", 71: "neve debole",
                        73: "neve", 75: "neve forte", 80: "rovesci", 95: "temporale",
                    }
                    cond = desc_map.get(wmo, "variabile")
                    t_now = cur.get("temperature_2m", "?")
                    t_min = (daily.get("temperature_2m_min") or ["?"])[0]
                    t_max = (daily.get("temperature_2m_max") or ["?"])[0]
                    rain = (daily.get("precipitation_probability_max") or [0])[0]
                    return f"Torino: {t_now}°C ({cond}), min {t_min}° / max {t_max}°, pioggia {rain}%."
                except Exception:
                    return "Meteo non disponibile."

            async def _get_homelab() -> str:
                try:
                    homelab_host = os.environ.get("HOMELAB_HOST", "homelab")
                    r = await self._http.get(f"http://{homelab_host}:8080/api/metrics", timeout=3.0)
                    if r.status_code != 200:
                        return "Homelab Pi 5 non raggiungibile."
                    d = r.json()
                    s = d.get("system") or {}
                    ph = d.get("pihole") or {}
                    st = d.get("syncthing") or {}
                    uni = next((f for f in (st.get("folders") or []) if f.get("id") == "uni-backup"), None)
                    uni_txt = f"Uni {uni.get('completion')}% sync" if uni else ("Syncthing OK" if st.get("ok") else "Syncthing offline")
                    return (
                        f"Pi 5 ONLINE: CPU {s.get('cpu_pct')}% ({s.get('temp_c')}°C), "
                        f"RAM {(s.get('mem') or {}).get('pct')}%, SD {(s.get('disk') or {}).get('pct')}%, "
                        f"Pi-hole {ph.get('blocked', '?')} ads bloccate ({ph.get('percent_blocked', '?')}%), {uni_txt}."
                    )
                except Exception:
                    return "Homelab Pi 5 non raggiungibile."

            async def _get_cal() -> str:
                out_c, _ = await self._exec_tool("read_calendar", {"start_date": today_iso, "days": 1, "ack_it": ""})
                return out_c

            async def _get_mail() -> str:
                out_m, _ = await self._exec_tool("read_emails", {"hours_back": hb, "ack_it": ""})
                return out_m

            # Suppress nested say_ack during parallel briefing collection
            orig_say_ack = self.daemon.say_ack
            async def _noop_ack(_txt: str) -> None:
                return
            self.daemon.say_ack = _noop_ack
            try:
                weather_s, cal_s, mail_s, lab_s = await asyncio.gather(
                    _get_weather(), _get_cal(), _get_mail(), _get_homelab()
                )
            finally:
                self.daemon.say_ack = orig_say_ack

            board = (
                f"☀ METEO\n  {weather_s}\n\n"
                f"📅 CALENDARIO OGGI ({today_iso})\n  {cal_s.replace(chr(10), chr(10) + '  ')}\n\n"
                f"✉ EMAIL ULTIME {hb}H\n  {mail_s.replace(chr(10), chr(10) + '  ')}\n\n"
                f"🍓 HOMELAB PI 5\n  {lab_s}"
            )
            self.daemon.open_terminal_panel("briefing :: buongiorno", board)
            return board[:3500], None

        if name == "ask_agy":
            task = args["task"]
            self.daemon.active_tool = "AGY // DEEP AGENT"
            self.daemon.set_toast("AGY // DEEP AGENT")
            self.daemon.open_terminal_panel("agy :: stream-json", f"> task: {task}")
            await self.daemon.say_ack(ack or "Certo, passo la richiesta ad Antigravity.")
            ans = await self.daemon.agy.ask(
                task,
                on_tool=lambda lbl: self.daemon.append_terminal_line(f"[tool] {lbl}"),
            )
            self.daemon.append_terminal_line("[done]")
            return ans[:6000], ans

        return f"Tool sconosciuto: {name}", None

    def _list_gmail_tokens(self) -> list[tuple[str, Path]]:
        """Returns [(account_label, token_path), ...] for primary + any secondary gmail_*_token.json."""
        cfg_dir = Path.home() / ".config/jarvis"
        out: list[tuple[str, Path]] = []
        primary = cfg_dir / "gcal_token.json"
        if primary.exists():
            out.append(("personale", primary))
        for p in sorted(cfg_dir.glob("gmail_*_token.json")):
            lbl = p.name.removeprefix("gmail_").removesuffix("_token.json").strip().lower()
            if lbl:
                out.append((lbl, p))
        return out

    def _find_gcal_conflicts(
        self,
        svc: Any,
        dt_start: datetime.datetime,
        dt_end: datetime.datetime,
        ignore_event_id: str = "",
    ) -> list[str]:
        """Checks ALL personal + shared calendars for timed events overlapping [dt_start, dt_end)."""
        conflicts: list[str] = []
        cals = svc.calendarList().list().execute().get("items", [])
        for cal in cals:
            cid = cal.get("id", "")
            if not cid or cal.get("hidden") or "#holiday@" in cid or "#contacts@" in cid:
                continue
            is_primary = bool(cal.get("primary"))
            cname = (cal.get("summaryOverride") or cal.get("summary") or "").strip()
            tag = "" if is_primary else f"[{cname}] "
            try:
                evs = svc.events().list(
                    calendarId=cid,
                    timeMin=dt_start.isoformat(),
                    timeMax=dt_end.isoformat(),
                    singleEvents=True,
                    orderBy="startTime",
                ).execute().get("items", [])
            except Exception:
                continue
            for ev in evs:
                if ignore_event_id and ev.get("id") == ignore_event_id:
                    continue
                st = ev.get("start") or {}
                en = ev.get("end") or {}
                if "dateTime" not in st or "dateTime" not in en:
                    continue  # Ignore all-day banners as hard conflicts
                ev_s = datetime.datetime.fromisoformat(st["dateTime"]).astimezone(ROME_TZ)
                ev_e = datetime.datetime.fromisoformat(en["dateTime"]).astimezone(ROME_TZ)
                if ev_s < dt_end and ev_e > dt_start:
                    title = (ev.get("summary") or "Evento").strip()
                    conflicts.append(f"{tag}{title} ({ev_s.strftime('%H:%M')}-{ev_e.strftime('%H:%M')})")
        return conflicts

    async def respond(self, user_text: str) -> str:
        t0 = time.monotonic()

        # Instant local 0-API confirmation/cancellation for pending email drafts (immune to Groq 429!)
        if self._pending_email is not None:
            if (time.monotonic() - self._pending_email.get("ts", 0.0)) > 180.0:
                self._pending_email = None
            else:
                low_cmd = re.sub(r"[^a-zàèéìòù0-9 ]", "", user_text.lower()).strip()
                affirm = {
                    "si", "sì", "confermo", "conferma", "invia", "inviala", "invialo",
                    "ok", "okay", "vai", "procedi", "manda", "mandala", "mandalo",
                    "esatto", "certo", "yes", "fallo", "invio",
                    "si invia", "sì invia", "si inviala", "sì inviala",
                    "si confermo", "sì confermo", "ok invia", "ok inviala",
                    "ok vai", "vai pure", "procedi pure",
                }
                negate = {
                    "no", "annulla", "annullala", "cancella", "cancellala",
                    "lascia stare", "ferma", "fermati", "non inviare", "non inviarla",
                    "non mandare", "non mandarla", "nope", "no grazie",
                }
                if low_cmd in affirm:
                    pending = self._pending_email
                    self._pending_email = None
                    log.info("Local 0-API email confirmation matched (%r) -> sending directly", user_text)
                    _, spoken = await self._exec_tool("send_email", {**pending, "confirmed": True})
                    reply = spoken or "Email inviata."
                    self.history.append({"role": "user", "content": user_text})
                    self.history.append({"role": "assistant", "content": reply})
                    self.history = self.history[-8:]
                    return reply
                if low_cmd in negate:
                    self._pending_email = None
                    log.info("Local 0-API email cancellation matched (%r)", user_text)
                    self.daemon.open_terminal_panel("gmail :: cancelled", "[INVIO EMAIL ANNULLATO]")
                    self.daemon.set_toast("GMAIL // CANCEL")
                    reply = "Va bene, invio email annullato."
                    self.history.append({"role": "user", "content": user_text})
                    self.history.append({"role": "assistant", "content": reply})
                    self.history = self.history[-8:]
                    return reply

        # Deterministic trigger for morning/day briefing so Groq NEVER answers from stale history!
        low_req = re.sub(r"[^a-zàèéìòù0-9 ]", "", user_text.lower()).strip()
        if any(k in low_req for k in ("briefing", "riassunto della giornata", "riassunto del mattino", "comè la giornata", "come la giornata")):
            log.info("Direct briefing trigger matched (%r)", user_text)
            board, _ = await self._exec_tool("morning_briefing", {"hours_back": 14})
            self.history.append({"role": "user", "content": user_text})
            self.history = self.history[-8:]
            summary_msgs = [
                self._system_msg(),
                {
                    "role": "user",
                    "content": (
                        f"{user_text}\n\n"
                        f"--- BRIEFING LIVE AGGIORNATO ---\n{board}\n---\n"
                        f"Presenta questo briefing in italiano in 4-5 frasi naturali e chiare (meteo, calendario, mail, homelab)."
                    ),
                },
            ]
            try:
                data2 = await self._call_groq(summary_msgs, use_tools=False, max_tokens=512)
                reply = (data2["choices"][0]["message"].get("content") or "Briefing pronto sullo schermo.").strip()
            except RuntimeError:
                reply = "Ho preparato il briefing completo sul pannello qui sotto."
            self.history.append({"role": "assistant", "content": reply})
            log.info("Briefing done in %.2fs", time.monotonic() - t0)
            return reply

        self.history.append({"role": "user", "content": user_text})
        # Keep conversation window compact to stay well below Groq free-tier TPM limits
        self.history = self.history[-8:]

        wants_deep = any(
            k in user_text.lower()
            for k in ("approfond", "esaustiv", "dettagl", "spiegami bene", "per filo e per segno", "tutto su")
        )
        msgs = [self._system_msg(), *self.history]
        try:
            data = await self._call_groq(msgs, use_tools=True, max_tokens=2048 if wants_deep else 1024)
        except RuntimeError as e:
            log.warning("Groq unavailable (%s) — falling back seamlessly to AGY", e)
            self.daemon.active_tool = "AGY // FALLBACK"
            self.daemon.set_toast("GROQ 429 -> AGY")
            reply = await self.daemon.agy.ask(user_text)
            self.history.append({"role": "assistant", "content": reply})
            return reply

        choice = data["choices"][0]["message"]
        tool_calls = choice.get("tool_calls") or []

        if not tool_calls:
            reply = (choice.get("content") or "").strip()
            self.history.append({"role": "assistant", "content": reply})
            log.info("Groq direct reply in %.2fs", time.monotonic() - t0)
            return reply

        # Execute tool calls (usually 1)
        direct_spoken: Optional[str] = None
        tool_summaries: list[str] = []
        last_tool_out = ""
        for tc in tool_calls:
            fn = tc["function"]["name"]
            try:
                fargs = json.loads(tc["function"].get("arguments") or "{}")
            except Exception:
                fargs = {}
            log.info("Groq tool call (%.2fs): %s(%s)", time.monotonic() - t0, fn, fargs)
            out_str, override = await self._exec_tool(fn, fargs)
            last_tool_out = out_str
            tool_summaries.append(f"[Risultato {fn}]\n{out_str}")
            if override:
                direct_spoken = override

        if direct_spoken:
            self.history.append({"role": "assistant", "content": direct_spoken})
            log.info("Groq+tool done in %.2fs (direct)", time.monotonic() - t0)
            return direct_spoken

        # Final concise Italian voice summary — pass plain text (NO tool_calls/role:tool!)
        # Prevents Groq HTTP 400 "Tool choice is none, but model called a tool" on gpt-oss models!
        t1 = time.monotonic()
        tool_blob = "\n\n".join(tool_summaries)[:5500]
        summary_msgs = [
            self._system_msg(),
            *self.history[:-1],
            {
                "role": "user",
                "content": (
                    f"{user_text}\n\n"
                    f"--- DATI RACCOLTI DAI TOOL ---\n{tool_blob}\n---\n"
                    f"Rispondi ora in italiano in modo diretto basandoti SOLO sui dati sopra."
                ),
            },
        ]
        try:
            data2 = await self._call_groq(summary_msgs, use_tools=False, max_tokens=2048 if wants_deep else 512)
            reply = (data2["choices"][0]["message"].get("content") or "Fatto.").strip()
        except RuntimeError as e:
            log.warning("Groq summary fallback (%s) — using direct tool result", e)
            lines = [ln.strip() for ln in last_tool_out.splitlines() if ln.strip() and not ln.strip().endswith(":")]
            reply = (" ".join(lines[:3]) if lines else "Operazione completata.").strip()[:320]
        self.history.append({"role": "assistant", "content": reply})
        log.info("Groq+tool total %.2fs (summary %.2fs)", time.monotonic() - t0, time.monotonic() - t1)
        return reply

    async def close(self) -> None:
        await self._http.aclose()
