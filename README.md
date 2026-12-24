# J.A.R.V.I.S. 3.0 — Voice & Text Desktop HUD Assistant

A modular, low-latency, Iron Man-inspired personal AI assistant built for **Arch Linux + Hyprland + PipeWire + Quickshell**, featuring real-time WebRTC Acoustic Echo Cancellation (AEC3), local wake-word & VAD detection, deterministic Level-0 playbooks, multi-model LLM function calling with automatic failover, Google Workspace integration, local PDF/document search, and a responsive QML Arc Reactor HUD.

![J.A.R.V.I.S. 3.0 HUD Preview](docs/hud_preview.png)

---

## Architecture

```mermaid
flowchart LR
    MIC["PipeWire Mic + WebRTC AEC3"] --> OWW["openWakeWord + Silero VAD (ONNX)"]
    HUD["Quickshell QML HUD (WebSocket :8765)"] <--> DAEMON["jarvis_daemon.py (asyncio)"]
    OWW --> STT["Groq Whisper-large-v3 (+ Google fallback)"]
    STT --> DAEMON
    DAEMON --> L0["Level-0 Playbook (commands.yaml · ~10ms WAV cache)"]
    DAEMON --> BRAIN["Groq Function Calling (Qwen3.8 → GPT-OSS 120B/20B)"]
    BRAIN --> TOOLS["Local Tools: Hyprland · Calendar/Gmail OAuth2 · Local PDF RAG · Homelab · Arduino"]
    BRAIN --> AGY["Deep Agent Fallback (AGY / Notion MCP / Coding)"]
    DAEMON --> TTS["Edge-TTS + FFmpeg Stark Vocal FX → AEC Reference Sink"]
```

---

## Key Features

- **Low-Latency Audio Pipeline with Hardware AEC3:**
  - PipeWire WebRTC Echo Cancellation (`60-jarvis-aec.conf`) with high-pass filtering to remove hardware DC offset, noise suppression, and live **barge-in interruption** while speaking.
  - Local ONNX **openWakeWord** (`hey_jarvis`) + **Silero VAD** with 1.04s circular pre-roll buffer and hysteresis thresholds to eliminate clipped sentence starts/ends.
  - Pre-cached **Edge-TTS + FFmpeg vocal FX** (`~10ms` playback for greetings & deterministic commands).
- **3-Tier Hybrid Execution Brain:**
  - **Tier 0 (Local Deterministic Playbook):** `commands.yaml` matches frequent OS/Hyprland/media/power commands locally with **0 API calls**.
  - **Tier 1 (Groq Native Function Calling):** Automatic model rotation & cooldown across `qwen/qwen3.8-27b`, `openai/gpt-oss-120b`, and `openai/gpt-oss-20b` (`~0.5–0.8s` latency).
  - **Tier 2 (Deep Agent Escalation):** Delegates complex coding, debugging, repository analysis, and Notion MCP tasks on demand.
- **Real-World Integrations:**
  - **Google Calendar v3 (Read & Write):** Reads personal + shared calendars, detects overlaps before creating/moving events, supports recurring RFC5545 `RRULE` series, native locations/reminders, and automatic private ICS fallback.
  - **Multi-Account Gmail (Read & Send with 2-Step Confirmation):** Summarizes overnight emails across multiple accounts and requires explicit preview confirmation — handled **locally with 0 LLM calls** so confirmations never hit API rate limits.
  - **Local PDF & Notes Search (`local_rag.py`):** On-demand `pdftotext` extraction with `mtime`-keyed caching (~0.2s search across 700+ university PDFs and markdown notes with exact page citations).
  - **Parallel Morning Briefing:** Single-shot parallel aggregation of local weather (Open-Meteo), today's calendar, overnight emails, and Raspberry Pi Homelab telemetry.
  - **Hardware Automation:** `udev` + `systemd --user` hook automatically starts J.A.R.V.I.S. when docked and cleanly terminates all processes (0% CPU/mic) when unplugged; includes USB serial control for Arduino/ESP32.
- **Responsive Quickshell QML HUD:**
  - Adapts automatically between vertical portrait monitors and horizontal laptop screens.
  - Live Arc Reactor audio visualizer, collapsible real-time console output panel, and manual text prompt bar (muted by default with 1-click voice toggle).
  - Hot-reloaded `rules.md` persona/instructions and persistent JSON memory (`chmod 600`).

---

## Engineering Challenges Solved

1. **Microphone DC Offset & Acoustic Echo Barge-In:** Solved a `+6136` hardware DC offset on ThinkPad AMD mic input using PipeWire WebRTC high-pass filtering + NumPy DC removal, paired with an AEC reference playback sink so users can interrupt Jarvis mid-sentence.
2. **Free-Tier Rate-Limit Resilience:** Reduced 2-step email confirmation from 4 LLM calls to 1 call by handling explicit `"yes/no"` confirmations locally in Python, added per-model 60s cooldown rotation, and eliminated Groq HTTP 400 `tool_use_failed` errors on summary turns by sanitizing tool responses into plain-text summary prompts.
3. **Security Hygiene:** All API keys, OAuth tokens, and persistent memories live outside the repository under `~/.config/jarvis/` with `chmod 600` permissions.

---

## Quick Start

### 1. Prerequisites (Arch Linux)
```bash
sudo pacman -S python uv pipewire ffmpeg poppler quickshell hyprland
```

### 2. Python Virtual Environment
```bash
uv venv ~/.local/share/jarvis/venv --python 3.12
uv pip install --python ~/.local/share/jarvis/venv/bin/python -r requirements.txt
```

### 3. Configuration
```bash
cp rules.example.md rules.md
cp commands.example.yaml commands.yaml
mkdir -p ~/.config/jarvis && chmod 700 ~/.config/jarvis
echo 'GROQ_API_KEY=your_groq_key_here' > ~/.config/jarvis/secrets.env
chmod 600 ~/.config/jarvis/secrets.env
```

### 4. PipeWire AEC & Systemd Service
```bash
ln -sf "$PWD/pipewire/60-jarvis-aec.conf" ~/.config/pipewire/pipewire.conf.d/
ln -sf "$PWD/systemd/jarvis.service" ~/.config/systemd/user/
systemctl --user restart pipewire
systemctl --user daemon-reload && systemctl --user start jarvis.service
```

---

## Tech Stack

`Python 3.12 (asyncio)` · `QML / Quickshell` · `PipeWire WebRTC AEC3` · `ONNX Runtime (openWakeWord, Silero VAD)` · `Groq API (Whisper-v3, Qwen, GPT-OSS)` · `Edge-TTS` · `FFmpeg` · `Google Calendar & Gmail API v3` · `Hyprland` · `systemd` · `udev`

## License

MIT License — see [LICENSE](LICENSE).
