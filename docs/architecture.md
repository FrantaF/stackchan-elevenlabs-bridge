# Architecture

This document explains how the bridge works and why it is built the way it is. For setup, see the [README](../README.md) and [ElevenLabs setup](elevenlabs-setup.md).

## The problem

The StackChan runs XiaoZhi firmware, which speaks its own protocol: Opus audio and JSON control messages over a WebSocket, plus MCP JSON-RPC for controlling the hardware. ElevenLabs Agents speak a different protocol: base64 PCM and JSON events over a WebSocket that needs a signed URL, which in turn needs an API key.

Neither side can be changed easily. The robot firmware is stock apart from a few patched URL strings, and the ElevenLabs API is what it is. So the bridge sits in the middle and translates.

## Components

```mermaid
flowchart LR
    R["StackChan<br/>ESP32-S3, XiaoZhi 1.6.2"]
    subgraph B["bridge.py (FastAPI + asyncio)"]
        OTA["POST /ota/<br/>discovery"]
        WS["WS /ws<br/>session handler"]
        T["AudioTranscoder<br/>Opus ⇄ PCM"]
        M["MCP proxy<br/>allowlist + clamping"]
    end
    EL["ElevenLabs Agent<br/>(Claude as LLM)"]

    R -- "1. HTTP POST" --> OTA
    R <-- "2. WebSocket: Opus + JSON + MCP" --> WS
    WS --- T
    WS --- M
    WS <-- "WSS: base64 PCM + events" --> EL
```

1. **Discovery.** On boot the robot calls `POST /ota/` (the patched OTA URL). The bridge answers with the WebSocket URL to use. It also logs the firmware version and the running OTA slot, which is how you confirm the patch landed on the right slot.
2. **Session.** The robot opens `WS /ws`. The bridge opens a matching connection to ElevenLabs and relays between them until either side ends.

Everything lives in one file, `bridge.py` (~600 lines). The one-time robot setup is handled by three separate scripts in `scripts/`: `backup_flash.py` (full flash backup), `patch_firmware.py` (URL patch) and `flash_firmware.py` (validate and flash, or restore the backup).

## Session lifecycle

```mermaid
sequenceDiagram
    participant R as Robot
    participant B as Bridge
    participant E as ElevenLabs

    R->>B: hello (Opus 16 kHz, features: mcp)
    B->>R: hello (Opus 24 kHz, 60 ms frames)
    B->>R: MCP initialize
    B->>E: GET signed URL (API key)
    B->>E: connect + conversation_initiation_client_data
    B->>R: MCP set_led_color (persona colour)
    Note over B: relay tasks start
    R->>B: MCP initialize result
    B->>R: notifications/initialized
    E->>B: conversation_initiation_metadata (output format)

    loop Each turn
        R->>B: Opus mic frames
        B->>E: user_audio_chunk (PCM 16 kHz)
        E->>B: user_transcript
        B->>R: stt (subtitle)
        E->>B: agent_response with [emotion] tags
        B->>R: llm emotion + tts sentence_start (clean text)
        E->>B: audio (PCM)
        B->>R: tts start, paced Opus frames, tts stop
    end
```

The session ends when any of these finishes first: the robot disconnects, ElevenLabs closes (for example the agent calls `end_call`), or the idle watchdog fires (60 s with no activity while the robot isn't speaking). The bridge then lets queued audio play out for up to 4 s so the last sentence isn't cut off, cancels the remaining tasks and releases the session lock.

## Concurrency: four tasks per session

Each session runs four asyncio tasks that share one small `SessionState` object:

| Task | Reads from | Does |
|---|---|---|
| `robot_to_el` | Robot WebSocket | Decodes Opus mic frames to PCM and forwards them to ElevenLabs. Routes MCP replies to the waiting caller. Handles `abort` (touch to interrupt). |
| `el_to_robot` | ElevenLabs WebSocket | Handles transcripts, agent text and emotions, audio, client tool calls, handoffs, interruptions and pings. |
| `pacer_task` | Outbound audio queue | Sends Opus frames to the robot at a steady rate and sends `tts start` / `tts stop` around each reply. |
| `idle_watchdog` | Session state | Ends the session after the idle timeout. |

Client tool calls and LED/nod cues run as separate short-lived tasks (`spawn_task`), so a 3 s MCP timeout on the robot never blocks the ElevenLabs receive loop.

### Event mapping

| ElevenLabs event | Bridge action | Robot message |
|---|---|---|
| `user_transcript` | show what the user said | `stt` |
| `agent_response` | extract `[emotion]` tags, strip them from text | `llm` (emotion), `tts sentence_start` |
| `audio` | PCM → resample → Opus 60 ms frames → queue | binary Opus frames |
| `client_tool_call` | validate, clamp, call robot MCP, return result | MCP `tools/call` |
| `agent_transfer` / `transfer_to_agent` | switch persona | LED colour + nod |
| `interruption` | flush the audio queue | `tts stop` |
| `ping` | reply `pong` | — |

| Robot message | Bridge action |
|---|---|
| binary Opus | decode → PCM → `user_audio_chunk` |
| `mcp` | resolve the pending MCP call by id |
| `abort` (touch) | drop the rest of this reply's audio, `tts stop` |
| `listen start` | accept audio again for the next turn |

## Audio path

- **Uplink:** the robot sends Opus at 16 kHz. The bridge decodes it to 16-bit PCM at 16 kHz, base64-encodes it and sends it to ElevenLabs as `user_audio_chunk`.
- **Downlink:** ElevenLabs sends PCM (16 kHz by default; the bridge reads the real format from `conversation_initiation_metadata`). The bridge resamples to 24 kHz, cuts it into 1440-sample chunks (60 ms) and encodes each chunk as one Opus packet, which is what the robot announced in its hello.
- **Pacing:** ElevenLabs sends audio faster than real time, and the ESP32's buffer is small. The pacer sends one 60 ms frame every 55 ms: slightly faster than playback so the robot never runs dry, but not a burst that would overflow it. When the queue has been empty for 250 ms, the bridge sends `tts stop` and the robot goes back to listening.

## Robot control (MCP)

The firmware exposes its hardware as MCP tools, and it exposes more than this project needs, including reboot. So the bridge never passes the agent's requests straight through:

- **Allowlist.** Only `set_head_angles`, `get_head_angles` and `set_led_color` can be called. Anything else raises before reaching the robot.
- **Agent-facing tools are a separate layer.** The agent sees three client tools (`nod_head`, `set_head_angles`, `set_led_color`) defined in ElevenLabs. The bridge maps them to MCP calls.
- **Clamping.** Yaw is limited to −45…45°, pitch to 0…60°, speed to 100…500 and LED channels to 0…168. A bad value from the model moves the head less, not off its range.
- **Request tracking.** Each call gets an id and an `asyncio.Future`. The reply from the robot resolves it; a 3 s timeout turns a lost reply into an error the agent can see, rather than a hang.

## Emotions

The agent's system prompt tells it to start each reply with one tag from a closed list (`[happy]`, `[sad]`, `[doubtful]` …). The bridge finds the tags, sends each as an `llm` emotion message so the face changes, and strips them so the subtitle shows clean text. Unknown tags are ignored and stripped. A closed list means a creative model can't send the face into a state the firmware doesn't have.

## Two personas and handoff

There are two ElevenLabs agents with different personas. The agent can call ElevenLabs' `transfer_to_agent` system tool to hand over. When the bridge sees the transfer, it changes the LED colour (teal for primary, magenta for secondary) and nods, so you can see who you're talking to. The handoff itself happens inside ElevenLabs; the bridge only makes it visible.

The bridge accepts either event shape for the transfer (`agent_transfer` or an `agent_tool_response` for `transfer_to_agent`), because the exact event wasn't confirmed at the time of writing.

## Guards

- **One session at a time.** A global lock rejects a second robot connection with close code 1013 (try again later).
- **Reconnect circuit breaker.** If a session lasts under 5 s, the bridge refuses new sessions for 15 s. Early on, a failing session made the robot reconnect in a tight loop, and each attempt opened a new ElevenLabs conversation and used credits. The breaker stops that.
- **Idle timeout.** Prevents a forgotten session from running (and billing) indefinitely.

## Measuring latency

The bridge logs p50/p95 at the end of each session for:

- **Voice-to-voice:** from the last uplink frame that sounded like speech (RMS above `SPEECH_RMS_THRESHOLD`) to the first Opus frame of the reply being sent to the robot. Frames are only considered while the robot is silent, and only the first frame of each reply counts.
- **Uplink and downlink transcode time** per frame.
- **MCP round trip** to the robot.

What voice-to-voice does *not* include: mic capture and encoding on the robot, Wi-Fi, and the robot's playback buffer. It's the time the bridge plus ElevenLabs take, which is the part this project can influence. The RMS threshold needs calibrating per room; the summary prints the p10/p90 RMS to help.

## Design decisions

**Why a bridge instead of putting ElevenLabs on the robot?** The robot would need new firmware: a different audio format, TLS WebSockets, base64 JSON framing and an API key stored on the device. The bridge keeps the firmware stock (only URL strings are patched), keeps the API key off the device, and makes the whole thing debuggable from a laptop.

**Why patch URLs instead of writing new firmware?** It's the smallest change that works and it's reversible: you back up the full flash first (`scripts/backup_flash.py`), and restoring is one command. Besides the OTA URL, the patcher by default also redirects the vendor's EzData cloud and telemetry endpoints to addresses that go nowhere (`--keep-m5-cloud` leaves them alone).

**Why a single file?** It's a ~600-line relay with one job. Splitting it into modules would add navigation without adding clarity. If it grows (local models, more tools), the transcoder and MCP proxy are the natural first splits.

**Why asyncio tasks instead of threads?** Everything is I/O waiting on two sockets and a queue. Tasks make the shared state safe without locks, because only one task runs at a time between `await`s.

## Known limitations

- **No voice barge-in.** In the stock "auto" listening mode the robot stops sending mic audio while it speaks, so you can't interrupt it by talking. Touching the screen (`abort`) does work. Fixing this needs firmware changes: keeping the mic open while speaking plus echo cancellation, so the robot doesn't hear itself. That's out of scope for a project that keeps the firmware stock.
- **Cloud inference.** Speech recognition, the LLM and text-to-speech all run in ElevenLabs. Nothing runs locally yet.
- **One robot per bridge.** By design, via the session lock.
- **Tested on one firmware version** (XiaoZhi 1.6.2). The patcher looks for specific URL strings and will refuse to patch if they aren't found.

## Tests

`tests/test_bridge.py` covers emotion parsing, Opus packetisation in both directions, argument clamping, the MCP allowlist, the speech-gated latency metric, and the firmware patcher (including the image checksum and SHA-256). CI runs them on Python 3.11 on every push.
