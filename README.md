# StackChan × ElevenLabs Agents Bridge

An open-source, low-latency protocol bridge connecting an **M5Stack StackChan** desktop robot (tested on firmware **1.6.2**) to **ElevenLabs Agents (powered by Claude)** over a local network. The robot only talks to your local bridge.

> **Disclaimer:** This project is an independent open-source integration and is not affiliated with, endorsed by, or sponsored by M5Stack Technology Co., Ltd. or ElevenLabs Inc. Flashing or modifying device firmware is performed at your own risk; always create and verify a full flash backup first.

## Architecture

```text
[M5Stack StackChan (ESP32-S3, FW 1.6.2)]
   │  HTTP POST /ota/ (discovery)
   │  WS /ws (16kHz Opus in / 24kHz Opus out + JSON UI + MCP JSON-RPC)
   ▼
[Local Python Bridge (FastAPI + PyAV + Asyncio)]
   ├── Real-time Opus <-> PCM Transcoder & 60ms Frame Pacer
   ├── Closed-Enum Emotion Parser -> Facial Expression & Subtitle Sync
   ├── Allowlisted MCP Proxy -> Servo Head Angles & Onboard RGB LED
   ├── Multi-Persona Handoff Listener -> Visual LED & Nod Cues
   ├── Reconnect Circuit Breaker & Session Lifecycle Watchdog
   └── Per-Hop & Voice-to-Voice Latency Telemetry (p50 / p95)
   │
   ▼  WSS (Signed URL, Base64 PCM + Events + Client Tools)
[ElevenLabs Agents + Claude]
```

For how the bridge works internally and why it is built this way, see **[docs/architecture.md](docs/architecture.md)**.

Read the build story: [Devlog #1](docs/devlog/01-building-the-bridge.md)

## Requirements
- **Python 3.11+** (tested on macOS Apple Silicon & Ubuntu CI)
- **M5Stack StackChan** (CoreS3 + servo base, stock firmware `1.6.2`)
- **ElevenLabs account** with a scoped API key (`ElevenAgents: Write`)

## 1. Robot Setup (One-Time Local Redirect)

> **Important:** Always back up your full 16 MB flash before writing to your device. Never commit flash backups (`*.bin`) or `.env` to Git.

### Step A: Back Up the Full 16 MB Flash
Connect a data-capable USB-C cable directly to the **CoreS3 head unit port** (not the base port) and dump a verified 16 MB backup:

```bash
python3 scripts/backup_flash.py --out stackchan_full_backup.bin
```

### Step B: Detect Active OTA Slot & Patch the OTA Endpoint
Units that have received an M5Stack OTA update boot from **`ota_1` (`0x510000`)** rather than `ota_0` (`0x20000`). `scripts/patch_firmware.py` inspects `otadata` using ESP-IDF CRC32 sequence rules to detect the active slot, redirects the XiaoZhi OTA URL to your host (the full URL `http://<ip>:<port>/ota/` must be shorter than 37 bytes), and recomputes the ESP32-S3 XOR checksum and SHA-256 digest:

```bash
python3 scripts/patch_firmware.py \
  --backup stackchan_full_backup.bin \
  --ip <YOUR_HOST_IP> \
  --out patched_ota.bin
```

### Step C: Validate & Flash the Patched Slot
`scripts/flash_firmware.py` verifies the ESP32-S3 XOR checksum and SHA-256 hash before flashing. Run the exact command Step B printed, which uses the slot it detected (`ota_0` or `ota_1`):

```bash
python3 scripts/flash_firmware.py --image patched_ota.bin --slot <SLOT>
```

Disconnect the CoreS3 USB-C cable after flashing so the head servos move freely. When StackChan connects to your bridge, confirm in the bridge log that `[OTA] POST ... (fw=1.6.2, running_slot=...)` matches the slot you flashed.

*(To restore factory state at any time: `python3 scripts/flash_firmware.py --image stackchan_full_backup.bin --restore`).*

## 2. Bridge & ElevenLabs Agent Setup

### Local Server
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Configure ELEVENLABS_API_KEY, ELEVENLABS_AGENT_ID, and PUBLIC_HOST
python3 bridge.py
```

### ElevenLabs Agent Configuration
See **[docs/elevenlabs-setup.md](docs/elevenlabs-setup.md)** for full step-by-step screenshots/settings, system prompts, and copy-pasteable Client Tool JSON schemas.

1. **API Key Scope:** Create a scoped API key with **ElevenAgents → Write** only.
2. **Audio Format:** Set agent input/output audio to **PCM 16000 Hz**.
3. **System Tools:** Enable **`end_call`** (and **`transfer_to_agent`** if using two personas).
4. **Client Tools (Enable *Wait for response*):**
   - `nod_head` (`{}`)
   - `set_head_angles` (`yaw`: `-45..45`, `pitch`: `0..60`, `speed`: `100..500`)
   - `set_led_color` (`red`: `0..168`, `green`: `0..168`, `blue`: `0..168`)
5. **System Prompt Tag Rule:** Instruct the agent to prefix every reply with one tag from `[neutral]`, `[happy]`, `[laughing]`, `[sad]`, `[crying]`, `[angry]`, `[doubtful]`, `[sleepy]`, `[Zzz]`.

## Known Limitations

No voice barge-in (touch the screen to interrupt), cloud inference, one robot per bridge, and tested on firmware 1.6.2 only. Details in **[docs/architecture.md](docs/architecture.md#known-limitations)**.

## Running Tests

```bash
pytest -v
```
