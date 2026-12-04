from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

import av
import httpx
import numpy as np
import uvicorn
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect

load_dotenv()

ELEVENLABS_API_KEY = os.environ["ELEVENLABS_API_KEY"]
ELEVENLABS_AGENT_ID = os.environ["ELEVENLABS_AGENT_ID"]
ELEVENLABS_SECONDARY_AGENT_ID = os.getenv("ELEVENLABS_SECONDARY_AGENT_ID", "")
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
PUBLIC_HOST = os.getenv("PUBLIC_HOST", "")
if not PUBLIC_HOST:
    raise SystemExit("PUBLIC_HOST is not set: put this computer's LAN IP in .env (the robot connects to it)")
IDLE_TIMEOUT_SEC = float(os.getenv("IDLE_TIMEOUT_SEC", "60"))
COOLDOWN_SEC = float(os.getenv("RECONNECT_COOLDOWN_SEC", "15"))
SPEECH_RMS_THRESHOLD = float(os.getenv("SPEECH_RMS_THRESHOLD", "300.0"))

VALID_EMOTIONS = {"happy", "laughing", "angry", "sad", "crying", "Zzz", "sleepy", "doubtful", "neutral"}
EMOTION_CANONICAL = {e.lower(): e for e in VALID_EMOTIONS}
TAG_RE = re.compile(r"\[([a-zA-Z0-9_-]+)\]")

ALLOWED_MCP_TOOLS = {
    "self.robot.set_head_angles",
    "self.robot.get_head_angles",
    "self.robot.set_led_color",
}

PERSONA_COLORS = {
    "primary": (0, 140, 168),
    "secondary": (168, 50, 140),
}

app = FastAPI()
_session_lock = asyncio.Lock()
_last_el_attempt: float = 0.0
_last_el_failed: bool = False


def clamp(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def pcm_rms(pcm_bytes: bytes) -> float:
    if len(pcm_bytes) < 2:
        return 0.0
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float64)
    return float(np.sqrt(np.mean(samples * samples)))


def extract_emotion_and_clean_text(text: str) -> tuple[str | None, str]:
    emotion = None
    for match in TAG_RE.finditer(text):
        key = match.group(1).lower()
        if key in EMOTION_CANONICAL and emotion is None:
            emotion = EMOTION_CANONICAL[key]
    cleaned = TAG_RE.sub("", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return emotion, cleaned


@dataclass
class SessionState:
    tts_speaking: bool = False
    drop_current_turn_audio: bool = False
    active_persona: str = "primary"
    last_activity: float = 0.0


class SessionMetrics:
    def __init__(self, speech_rms_threshold: float = SPEECH_RMS_THRESHOLD) -> None:
        self.speech_rms_threshold = speech_rms_threshold
        self.voice_to_voice_ms: list[float] = []
        self.uplink_transcode_ms: list[float] = []
        self.downlink_transcode_ms: list[float] = []
        self.mcp_rtt_ms: list[float] = []
        self.uplink_rms_values: list[float] = []
        self._last_speech_opus_at: float | None = None
        self._awaiting_first_downlink: bool = False

    def observe_uplink_frame(self, pcm_bytes: bytes) -> None:
        rms = pcm_rms(pcm_bytes)
        self.uplink_rms_values.append(rms)
        if rms >= self.speech_rms_threshold:
            self._last_speech_opus_at = time.perf_counter()
            self._awaiting_first_downlink = True

    def mark_first_downlink_tx(self) -> None:
        if self._awaiting_first_downlink and self._last_speech_opus_at is not None:
            dt_ms = (time.perf_counter() - self._last_speech_opus_at) * 1000.0
            self.voice_to_voice_ms.append(dt_ms)
            self._awaiting_first_downlink = False

    @staticmethod
    def _stats(values: list[float]) -> str:
        if not values:
            return "n=0"
        arr = np.array(values, dtype=np.float64)
        p50 = float(np.percentile(arr, 50))
        p95 = float(np.percentile(arr, 95))
        return f"n={len(arr)} p50={p50:.2f}ms p95={p95:.2f}ms"

    def print_summary(self) -> None:
        print("\n=== SESSION LATENCY SUMMARY ===")
        print(f"  Voice-to-Voice     : {self._stats(self.voice_to_voice_ms)}")
        print(f"  Uplink Opus->PCM   : {self._stats(self.uplink_transcode_ms)}")
        print(f"  Downlink PCM->Opus : {self._stats(self.downlink_transcode_ms)}")
        print(f"  Robot MCP RTT      : {self._stats(self.mcp_rtt_ms)}")
        if self.uplink_rms_values:
            arr = np.array(self.uplink_rms_values, dtype=np.float64)
            print(f"  Uplink RMS (p10/p90): {np.percentile(arr, 10):.1f} / {np.percentile(arr, 90):.1f} (thresh={self.speech_rms_threshold:.0f})")
        print("===============================\n")


class AudioTranscoder:
    def __init__(self) -> None:
        self.opus_decoder = av.CodecContext.create("libopus", "r")
        self.opus_decoder.sample_rate = 16000
        self.opus_decoder.layout = "mono"
        self.opus_decoder.open()
        self.in_resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)

        self.out_rate = 16000
        self.out_resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
        self.opus_encoder = av.CodecContext.create("libopus", "w")
        self.opus_encoder.sample_rate = 24000
        self.opus_encoder.format = "s16"
        self.opus_encoder.layout = "mono"
        self.opus_encoder.bit_rate = 24000
        self.opus_encoder.options = {"application": "voip", "frame_duration": "60"}
        self.opus_encoder.open()

        self.pcm24_buffer = np.zeros(0, dtype=np.int16)
        self.pts = 0

    def set_elevenlabs_output_format(self, fmt: str) -> None:
        if fmt.startswith("pcm_"):
            try:
                rate = int(fmt.split("_", 1)[1])
                if rate != self.out_rate:
                    self.out_rate = rate
                    self.out_resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
                    print(f"[AUDIO] Downlink rate: {rate} Hz -> 24000 Hz Opus")
            except ValueError:
                pass

    def decode_uplink_opus(self, opus_bytes: bytes) -> bytes:
        pkt = av.Packet(opus_bytes)
        frames = self.opus_decoder.decode(pkt)
        pcm_chunks = []
        for frame in frames:
            for rframe in self.in_resampler.resample(frame):
                pcm_chunks.append(rframe.to_ndarray().astype(np.int16).tobytes())
        return b"".join(pcm_chunks)

    def encode_downlink_pcm(self, pcm_bytes: bytes) -> list[bytes]:
        if not pcm_bytes:
            return []
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = self.out_rate

        resampled_chunks = []
        for rframe in self.out_resampler.resample(frame):
            resampled_chunks.append(rframe.to_ndarray().reshape(-1).astype(np.int16))

        if resampled_chunks:
            self.pcm24_buffer = np.concatenate([self.pcm24_buffer, *resampled_chunks])

        opus_packets: list[bytes] = []
        while len(self.pcm24_buffer) >= 1440:
            chunk = self.pcm24_buffer[:1440].reshape(1, -1)
            self.pcm24_buffer = self.pcm24_buffer[1440:]

            out_frame = av.AudioFrame.from_ndarray(chunk, format="s16", layout="mono")
            out_frame.sample_rate = 24000
            out_frame.pts = self.pts
            out_frame.time_base = Fraction(1, 24000)
            self.pts += 1440

            for pkt in self.opus_encoder.encode(out_frame):
                opus_packets.append(bytes(pkt))
        return opus_packets

    def flush_downlink(self) -> None:
        self.pcm24_buffer = np.zeros(0, dtype=np.int16)


async def get_elevenlabs_signed_url() -> str:
    url = "https://" + "api.elevenlabs.io/v1/convai/conversation/get-signed-url"
    headers = {"xi-api-key": ELEVENLABS_API_KEY}
    params = {"agent_id": ELEVENLABS_AGENT_ID}
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url, headers=headers, params=params)
        if resp.status_code != 200 or not resp.text.strip():
            raise RuntimeError(f"ElevenLabs signed-url HTTP {resp.status_code}: {resp.text[:300]}")
        return resp.json()["signed_url"]


@app.api_route("/ota/", methods=["GET", "POST"])
async def ota(request: Request):
    running_slot = "unknown"
    fw_ver = "unknown"
    body = await request.body()
    if body:
        try:
            manifest = json.loads(body.decode("utf-8"))
            running_slot = manifest.get("ota", {}).get("label", "unknown")
            fw_ver = manifest.get("application", {}).get("version", "unknown")
        except Exception:
            pass
    print(f"[OTA] {request.method} from {request.client.host} (fw={fw_ver}, running_slot={running_slot})")
    return {
        "server_time": {"timestamp": int(time.time() * 1000), "timezone_offset": 0},
        "websocket": {"url": f"ws://{PUBLIC_HOST}:{PORT}/ws", "token": "local-dev-token"},
    }


@app.websocket("/ws")
async def ws_endpoint(robot_ws: WebSocket):
    global _last_el_attempt, _last_el_failed
    if _session_lock.locked():
        print("[GUARD] Rejected overlapping session while another is active")
        await robot_ws.close(code=1013)
        return
    now = time.monotonic()
    if _last_el_failed and (now - _last_el_attempt) < COOLDOWN_SEC:
        wait_rem = round(COOLDOWN_SEC - (now - _last_el_attempt), 1)
        print(f"[GUARD] Reconnect cooldown active ({wait_rem}s left)")
        await robot_ws.close(code=1013)
        return

    await _session_lock.acquire()
    _last_el_attempt = time.monotonic()
    el_connected_at = 0.0
    await robot_ws.accept()
    print("[ROBOT] WebSocket connected")

    transcoder = AudioTranscoder()
    metrics = SessionMetrics()
    state = SessionState(last_activity=time.monotonic())
    outbound_audio: asyncio.Queue[bytes] = asyncio.Queue()
    stop_event = asyncio.Event()
    mcp_seq = 10
    mcp_pending: dict[int, asyncio.Future[Any]] = {}
    background_tasks: set[asyncio.Task[Any]] = set()
    session_id = f"sc-{int(time.time())}"

    def spawn_task(coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)
        return task

    def clear_audio_queue() -> None:
        transcoder.flush_downlink()
        while not outbound_audio.empty():
            outbound_audio.get_nowait()

    async def call_robot_mcp(tool_name: str, arguments: dict[str, Any]) -> str:
        nonlocal mcp_seq
        if tool_name not in ALLOWED_MCP_TOOLS:
            raise PermissionError(f"Blocked disallowed MCP tool: {tool_name}")
        mcp_seq += 1
        req_id = mcp_seq
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        mcp_pending[req_id] = fut
        await robot_ws.send_json({
            "session_id": session_id,
            "type": "mcp",
            "payload": {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        })
        print(f"[MCP ->] {tool_name}({arguments})")
        t0 = time.perf_counter()
        try:
            res = await asyncio.wait_for(fut, timeout=3.0)
            metrics.mcp_rtt_ms.append((time.perf_counter() - t0) * 1000.0)
            return str(res)
        finally:
            mcp_pending.pop(req_id, None)

    async def set_persona_cue(persona_key: str, nod: bool = True) -> None:
        try:
            r, g, b = PERSONA_COLORS.get(persona_key, PERSONA_COLORS["primary"])
            await call_robot_mcp("self.robot.set_led_color", {"red": r, "green": g, "blue": b})
            if nod:
                await call_robot_mcp("self.robot.set_head_angles", {"yaw": 0, "pitch": 22, "speed": 240})
                await asyncio.sleep(0.28)
                await call_robot_mcp("self.robot.set_head_angles", {"yaw": 0, "pitch": 0, "speed": 240})
        except Exception as cue_err:
            print(f"[MCP WARN] Persona cue failed: {cue_err}")

    async def execute_client_tool(name: str, params: dict[str, Any]) -> str:
        if name == "nod_head":
            await call_robot_mcp("self.robot.set_head_angles", {"yaw": 0, "pitch": 24, "speed": 240})
            await asyncio.sleep(0.28)
            await call_robot_mcp("self.robot.set_head_angles", {"yaw": 0, "pitch": 0, "speed": 240})
            return "Nodded head"
        if name == "set_head_angles":
            yaw = clamp(params.get("yaw", 0), -45, 45)
            pitch = clamp(params.get("pitch", 0), 0, 60)
            speed = clamp(params.get("speed", 180), 100, 500)
            res = await call_robot_mcp("self.robot.set_head_angles", {"yaw": yaw, "pitch": pitch, "speed": speed})
            return f"Moved head to yaw={yaw}, pitch={pitch}: {res}"
        if name == "set_led_color":
            r = clamp(params.get("red", 0), 0, 168)
            g = clamp(params.get("green", 0), 0, 168)
            b = clamp(params.get("blue", 0), 0, 168)
            res = await call_robot_mcp("self.robot.set_led_color", {"red": r, "green": g, "blue": b})
            return f"Set LED to ({r}, {g}, {b}): {res}"
        return f"Unsupported tool: {name}"


    async def handle_client_tool_task(el_ws: Any, call: dict[str, Any]) -> None:
        call_id = call.get("tool_call_id")
        tool_name = call.get("tool_name", "")
        params = call.get("parameters", {})
        print(f"[TOOL] Executing {tool_name}({params})")
        try:
            result_str = await execute_client_tool(tool_name, params)
            is_error = False
        except Exception as tool_err:
            result_str = f"Error: {tool_err}"
            is_error = True
        try:
            await el_ws.send(json.dumps({
                "type": "client_tool_result",
                "tool_call_id": call_id,
                "result": result_str,
                "is_error": is_error,
            }))
        except Exception:
            pass

    try:
        hello_raw = await robot_ws.receive_text()
        print(f"[ROBOT <-] {hello_raw}")
        await robot_ws.send_json({
            "type": "hello",
            "transport": "websocket",
            "version": 1,
            "session_id": session_id,
            "audio_params": {"format": "opus", "sample_rate": 24000, "channels": 1, "frame_duration": 60},
        })

        await robot_ws.send_json({
            "session_id": session_id,
            "type": "mcp",
            "payload": {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "stackchan-bridge", "version": "1.0.0"},
                },
            },
        })

        signed_url = await get_elevenlabs_signed_url()
        print("[EL] Connecting to ElevenLabs Agent...")

        async with websockets.connect(signed_url) as el_ws:
            el_connected_at = time.monotonic()
            print("[EL] Connected!")
            await el_ws.send(json.dumps({"type": "conversation_initiation_client_data"}))
            spawn_task(set_persona_cue("primary", nod=False))

            async def idle_watchdog() -> None:
                while not stop_event.is_set():
                    await asyncio.sleep(2.0)
                    if not state.tts_speaking and (time.monotonic() - state.last_activity) > IDLE_TIMEOUT_SEC:
                        print(f"[SESSION] Idle timeout ({IDLE_TIMEOUT_SEC}s), closing")
                        stop_event.set()
                        break

            async def pacer_task() -> None:
                while not stop_event.is_set():
                    try:
                        pkt = await asyncio.wait_for(outbound_audio.get(), timeout=0.25)
                    except asyncio.TimeoutError:
                        if state.tts_speaking and outbound_audio.empty():
                            state.tts_speaking = False
                            await robot_ws.send_json({"type": "tts", "state": "stop"})
                            print("[ROBOT ->] tts stop")
                            metrics.print_summary()
                        continue

                    state.last_activity = time.monotonic()
                    if not state.tts_speaking:
                        state.tts_speaking = True
                        metrics.mark_first_downlink_tx()
                        await robot_ws.send_json({"type": "tts", "state": "start"})
                        print("[ROBOT ->] tts start")

                    await robot_ws.send_bytes(pkt)
                    await asyncio.sleep(0.055)

            async def robot_to_el() -> None:
                while not stop_event.is_set():
                    msg = await robot_ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        break
                    if "bytes" in msg and msg["bytes"]:
                        t0 = time.perf_counter()
                        pcm = transcoder.decode_uplink_opus(msg["bytes"])
                        metrics.uplink_transcode_ms.append((time.perf_counter() - t0) * 1000.0)
                        if pcm:
                            if not state.tts_speaking:
                                metrics.observe_uplink_frame(pcm)
                            b64 = base64.b64encode(pcm).decode("ascii")
                            try:
                                await el_ws.send(json.dumps({"user_audio_chunk": b64}))
                            except websockets.exceptions.ConnectionClosed:
                                break
                    elif "text" in msg and msg["text"]:
                        try:
                            payload = json.loads(msg["text"])
                        except json.JSONDecodeError:
                            continue
                        mtype = payload.get("type")
                        if mtype == "mcp":
                            rpc = payload.get("payload", {})
                            print(f"[MCP <-] {rpc}")
                            rpc_id = rpc.get("id")
                            if rpc_id in mcp_pending and not mcp_pending[rpc_id].done():
                                mcp_pending[rpc_id].set_result(rpc.get("result"))
                            elif rpc_id == 1:
                                await robot_ws.send_json({
                                    "session_id": session_id,
                                    "type": "mcp",
                                    "payload": {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                })
                        elif mtype == "abort":
                            print("[ROBOT <-] Abort received, halting turn audio")
                            state.drop_current_turn_audio = True
                            clear_audio_queue()
                            if state.tts_speaking:
                                state.tts_speaking = False
                                await robot_ws.send_json({"type": "tts", "state": "stop"})
                        elif mtype == "listen" and payload.get("state") == "start":
                            state.drop_current_turn_audio = False
                        else:
                            print(f"[ROBOT <-] {msg['text']}")

            async def el_to_robot() -> None:
                async for raw in el_ws:
                    event = json.loads(raw)
                    etype = event.get("type")

                    if etype == "conversation_initiation_metadata":
                        meta = event.get("conversation_initiation_metadata_event", {})
                        out_fmt = meta.get("agent_output_audio_format", "pcm_16000")
                        transcoder.set_elevenlabs_output_format(out_fmt)
                        print(f"[EL <-] Session ready (out={out_fmt})")

                    elif etype in ("agent_transfer", "agent_tool_response") and (
                        etype == "agent_transfer"
                        or event.get("agent_tool_response", {}).get("tool_name") == "transfer_to_agent"
                    ):
                        transfer = event.get("agent_transfer_event") or event.get("agent_tool_response") or {}
                        target_id = transfer.get("to_agent_id", "")
                        if ELEVENLABS_SECONDARY_AGENT_ID and target_id == ELEVENLABS_SECONDARY_AGENT_ID:
                            state.active_persona = "secondary"
                        elif target_id == ELEVENLABS_AGENT_ID:
                            state.active_persona = "primary"
                        else:
                            state.active_persona = "secondary" if state.active_persona == "primary" else "primary"
                        print(f"[HANDOFF] Transferred to {state.active_persona} ({target_id}) -> LED & nod cue")
                        await robot_ws.send_json({"type": "llm", "emotion": "happy"})
                        spawn_task(set_persona_cue(state.active_persona, nod=True))

                    elif etype == "client_tool_call":
                        call = event.get("client_tool_call", {})
                        spawn_task(handle_client_tool_task(el_ws, call))

                    elif etype == "audio":
                        if state.drop_current_turn_audio:
                            continue
                        state.last_activity = time.monotonic()
                        audio_b64 = event.get("audio_event", {}).get("audio_base_64", "")
                        if audio_b64:
                            t0 = time.perf_counter()
                            pcm = base64.b64decode(audio_b64)
                            pkts = transcoder.encode_downlink_pcm(pcm)
                            metrics.downlink_transcode_ms.append((time.perf_counter() - t0) * 1000.0)
                            for pkt in pkts:
                                await outbound_audio.put(pkt)

                    elif etype == "user_transcript":
                        state.drop_current_turn_audio = False
                        text = event.get("user_transcription_event", {}).get("user_transcript", "")
                        if text and text.strip() != "...":
                            state.last_activity = time.monotonic()
                            print(f"[USER] {text}")
                            await robot_ws.send_json({"type": "stt", "text": text})

                    elif etype == "agent_response":
                        state.drop_current_turn_audio = False
                        raw_text = event.get("agent_response_event", {}).get("agent_response", "")
                        if raw_text:
                            state.last_activity = time.monotonic()
                            found_emotions = [
                                EMOTION_CANONICAL[m.group(1).lower()]
                                for m in TAG_RE.finditer(raw_text)
                                if m.group(1).lower() in EMOTION_CANONICAL
                            ]
                            _, clean_text = extract_emotion_and_clean_text(raw_text)
                            print(f"[AGENT] ({found_emotions or ['default']}) {clean_text}")
                            for emo in found_emotions:
                                await robot_ws.send_json({"type": "llm", "emotion": emo})
                                print(f"[ROBOT ->] emotion: {emo}")
                            if clean_text:
                                await robot_ws.send_json({
                                    "type": "tts",
                                    "state": "sentence_start",
                                    "text": clean_text,
                                })

                    elif etype == "interruption":
                        print("[EL <-] Interruption (barge-in)")
                        clear_audio_queue()
                        if state.tts_speaking:
                            state.tts_speaking = False
                            await robot_ws.send_json({"type": "tts", "state": "stop"})

                    elif etype == "ping":
                        ping_id = event.get("ping_event", {}).get("event_id")
                        await el_ws.send(json.dumps({"type": "pong", "event_id": ping_id}))

                    else:
                        print(f"[EL EVENT] {etype}: {json.dumps(event)[:240]}")

                print("[EL] Agent ended session")

            pacer = spawn_task(pacer_task())
            watchdog = spawn_task(idle_watchdog())
            rx_robot = spawn_task(robot_to_el())
            rx_el = spawn_task(el_to_robot())

            done, pending = await asyncio.wait(
                [watchdog, rx_robot, rx_el],
                return_when=asyncio.FIRST_COMPLETED,
            )

            drain_deadline = time.monotonic() + 4.0
            while not outbound_audio.empty() and time.monotonic() < drain_deadline:
                await asyncio.sleep(0.05)

            stop_event.set()
            for t in [*pending, pacer]:
                t.cancel()
            clear_audio_queue()

    except WebSocketDisconnect:
        print("[ROBOT] Disconnected")
    except Exception as exc:
        print(f"[ERROR] {type(exc).__name__}: {exc}")
    finally:
        stop_event.set()
        session_dur = (time.monotonic() - el_connected_at) if el_connected_at else 0.0
        _last_el_failed = session_dur < 5.0
        if _last_el_failed:
            print(f"[GUARD] Short/failed session ({session_dur:.1f}s) — {COOLDOWN_SEC}s cooldown armed")
        if _session_lock.locked():
            _session_lock.release()
        try:
            await robot_ws.close()
        except Exception:
            pass
        metrics.print_summary()
        print("[SESSION] Closed cleanly")


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
