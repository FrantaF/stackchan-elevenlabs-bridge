import hashlib
import os
import struct
import sys
from fractions import Fraction

import av
import numpy as np

os.environ.setdefault("ELEVENLABS_API_KEY", "test-key")
os.environ.setdefault("ELEVENLABS_AGENT_ID", "test-agent")
os.environ.setdefault("PUBLIC_HOST", "127.0.0.1")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import bridge
from scripts.patch_firmware import patch_app_image


def test_emotion_extraction_and_subtitle_cleaning():
    emo, text = bridge.extract_emotion_and_clean_text("[happy] Hello there! [unknown_tag] How are you?")
    assert emo == "happy"
    assert text == "Hello there! How are you?"

    emo_case, text_case = bridge.extract_emotion_and_clean_text("[zzz] Time to rest.")
    assert emo_case == "Zzz"
    assert text_case == "Time to rest."


def test_downlink_pcm_to_opus_packetization():
    tc = bridge.AudioTranscoder()
    tc.set_elevenlabs_output_format("pcm_16000")
    t = np.linspace(0, 0.18, 2880, endpoint=False)
    pcm16 = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16).tobytes()
    packets = tc.encode_downlink_pcm(pcm16)
    assert len(packets) == 2
    assert all(isinstance(p, bytes) and len(p) > 0 for p in packets)


def test_uplink_opus_to_pcm_decoding():
    enc = av.CodecContext.create("libopus", "w")
    enc.sample_rate = 16000
    enc.format = "s16"
    enc.layout = "mono"
    enc.options = {"application": "voip", "frame_duration": "60"}
    enc.open()

    samples = np.zeros((1, 960), dtype=np.int16)
    frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
    frame.sample_rate = 16000
    frame.pts = 0
    frame.time_base = Fraction(1, 16000)
    opus_pkt = bytes(next(iter(enc.encode(frame))))

    tc = bridge.AudioTranscoder()
    pcm_out = tc.decode_uplink_opus(opus_pkt)
    assert len(pcm_out) > 0


def test_clamp_safety_bounds():
    assert bridge.clamp(200, -45, 45) == 45
    assert bridge.clamp(-120, -45, 45) == -45
    assert bridge.clamp(999, 0, 168) == 168
    assert bridge.clamp(-10, 0, 168) == 0


def test_mcp_allowlist_blocks_dangerous_tools():
    assert "self.robot.set_head_angles" in bridge.ALLOWED_MCP_TOOLS
    assert "self.robot.set_led_color" in bridge.ALLOWED_MCP_TOOLS
    assert "self.reboot" not in bridge.ALLOWED_MCP_TOOLS
    assert "self.upgrade_firmware" not in bridge.ALLOWED_MCP_TOOLS


def test_session_metrics_ignores_silence_and_measures_speech_v2v():
    m = bridge.SessionMetrics(speech_rms_threshold=300.0)
    silence = np.zeros(960, dtype=np.int16).tobytes()
    speech = (np.ones(960, dtype=np.int16) * 2000).tobytes()

    m.observe_uplink_frame(silence)
    m.mark_first_downlink_tx()
    assert len(m.voice_to_voice_ms) == 0

    m.observe_uplink_frame(speech)
    m.mark_first_downlink_tx()
    m.mark_first_downlink_tx()
    assert len(m.voice_to_voice_ms) == 1
    assert m.voice_to_voice_ms[0] >= 0.0


def test_firmware_patcher_blocks_m5_cloud_and_recomputes_sha256():
    ota_orig = b"https://" + b"api.tenclass.net/xiaozhi/ota/\x00"
    ez_orig = b"https://ezdata" + b"2.example/api/v2/device/registerMac\x00"
    ws_orig = b"ws://" + b"47.113.125.164:12800\x00"

    payload = b"pad_" + ota_orig + b"_mid_" + ez_orig + b"_mid_" + ws_orig + b"_end"
    header = struct.pack("<BBBBI", 0xE9, 1, 0, 0, 0x40378000) + b"\x00" * 15 + b"\x01"
    seg_hdr = struct.pack("<II", 0x3C260020, len(payload))
    raw = bytearray(header + seg_hdr + payload)
    pad = (16 - ((len(raw) + 1) % 16)) % 16
    raw.extend(b"\x00" * (pad + 1 + 32))

    patched = patch_app_image(bytes(raw), b"http://" + b"192.168.1.50:8000/ota/", block_m5_cloud=True)
    assert (b"http://" + b"192.168.1.50:8000/ota/\x00") in patched
    assert (b"http://" + b"127.0.0.1/\x00") in patched
    assert (b"ws://" + b"127.0.0.1:1/\x00") in patched
    checksum_end = len(patched) - 32
    assert patched[checksum_end:] == hashlib.sha256(patched[:checksum_end]).digest()
