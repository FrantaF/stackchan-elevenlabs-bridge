
## Measured Latency (Apple Silicon + ESP32-S3 over Wi-Fi)

| Pipeline Hop | Sample Count (`n`) | p50 Latency | p95 Latency |
| :--- | :---: | :---: | :---: |
| **Uplink Transcode** (`16 kHz Opus -> 16 kHz PCM`) | 119 | **0.97 ms** | **1.23 ms** |
| **Downlink Transcode** (`16 kHz PCM -> 24 kHz Opus`) | 23 | **6.83 ms** | **35.10 ms** |
| **Robot Hardware MCP RTT** (`JSON-RPC -> Servo/LED ack`) | 3 | **100.63 ms** | **209.22 ms** |
