import os
import sys
from fractions import Fraction

import av
import numpy as np

os.environ.setdefault("ELEVENLABS_API_KEY", "test-key")
os.environ.setdefault("ELEVENLABS_AGENT_ID", "test-agent")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import bridge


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
