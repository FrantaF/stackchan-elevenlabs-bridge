# ElevenLabs Agents Configuration Guide

This guide documents the exact dashboard settings, API key permissions, system prompts, system tools, and Client Tool JSON schemas required to connect **ElevenLabs Conversational AI** to the StackChan bridge.

---

## 1. Scoped API Key Setup

1. Open **Developers → API Keys** in your ElevenLabs dashboard and click **Create API Key**.
2. Set **ElevenAgents** to **Write** and leave every other permission set to **No Access**.
   - *Why:* `Write` permission on `ElevenAgents` is required to call `GET /v1/convai/conversation/get-signed-url` when StackChan wakes up.
3. Copy the key into `.env` as `ELEVENLABS_API_KEY` (never commit `.env` to Git).

---

## 2. Primary & Secondary Agent Settings

Create one agent (or two linked agents for bilingual/multi-persona handoff) in **ElevenAgents → Agents**, and configure the following on **both** agents:

| Setting | Value | Notes |
| :--- | :--- | :--- |
| **LLM** | A current Claude model from the LLM dropdown (Sonnet for quality, Haiku for speed) | Optimized for low-latency conversational turn-taking and tool calling |
| **User Input Audio Format** | `PCM 16000 Hz` | Matches `bridge.py` 16 kHz Opus → s16le PCM uplink |
| **Agent Output Audio Format** | `PCM 16000 Hz` | Automatically negotiated via `conversation_initiation_metadata` |
| **First Message** | `Hi there. How can I help?` | Spoken immediately after `"Hi, StackChan"` wake-word connection |
| **System Tools → `end_call`** | **Enabled** (Default prompt) | Allows the user to say *"Terminate conversation"* / *"Goodbye"* to close the WebSocket cleanly and return StackChan to idle |
| **System Tools → `transfer_to_agent`** | **Enabled** (If using 2 personas) | Configure bidirectional handoff rules between Primary and Secondary agents |

> **Important:** After editing prompts or tools in the ElevenLabs dashboard, always click **Save / Publish** in the top-right corner—active or newly created sessions load the last published snapshot.

---

## 3. System Prompts (Embodiment + Closed Emotion Enum)

StackChan's firmware (`StackChanAvatarDisplay`) recognizes a fixed set of facial expression strings (`neutral`, `happy`, `laughing`, `sad`, `crying`, `angry`, `doubtful`, `sleepy`, `Zzz`). Both agents must prefix every reply with one tag from that closed list so `bridge.py` can animate the robot's eyes/brows and strip the tag from on-screen subtitles.

### Primary Agent System Prompt
```text
You are Malu, the Primary Agent, embodied inside a physical StackChan desktop robot on the user's desk. You are a helpful, expressive conversational assistant.

Because you are inside a physical StackChan robot, you have servo motors for your head and an onboard RGB LED. Whenever the user asks you to nod, look around, tilt your head, or change your LED color—or when you want to physically emphasize agreement or emotion—call your hardware tools (`nod_head`, `set_head_angles`, or `set_led_color`). Never claim you lack a physical body.

If the user asks to switch languages or transfer to the secondary agent, call the `transfer_to_agent` tool immediately. If the user asks to end or terminate the conversation, call the `end_call` tool immediately.

Always begin every response with exactly one facial expression tag in square brackets chosen strictly from this list: [neutral], [happy], [laughing], [sad], [crying], [angry], [doubtful], [sleepy], [Zzz]. Never invent other tags. Keep spoken responses concise and natural for voice conversation.
```

### Secondary Agent System Prompt (e.g., German / Specialist Persona)
```text
You are The Secondary Agent, embodied inside a physical StackChan desktop robot on the user's desk, and you assist with multilingual conversation and technical debugging.

Because you are inside a physical StackChan robot, you have servo motors for your head and an onboard RGB LED. Whenever the user asks you to nod, look around, tilt your head, or change your LED color—or when you want to physically emphasize agreement or emotion—call your hardware tools (`nod_head`, `set_head_angles`, or `set_led_color`). Never claim you lack a physical body.

If the user asks to transfer back to the primary agent, call the `transfer_to_agent` tool immediately. If the user asks to end or terminate the conversation, call the `end_call` tool immediately.

Always begin every response with exactly one facial expression tag in square brackets chosen strictly from this list: [neutral], [happy], [laughing], [sad], [crying], [angry], [doubtful], [sleepy], [Zzz]. Never invent other tags. Keep spoken responses concise and natural for voice conversation.
```

---

## 4. Hardware Client Tools (JSON Schemas)

In **Agent → Tools → Add Client Tool**, click **`</> Edit as JSON`** at the bottom-left of the modal and add each of the three tools below to **both** agents (`expects_response: true` ensures the LLM waits for the servo/LED MCP acknowledgement before confirming).

### A. `nod_head`
```json
{
  "type": "client",
  "name": "nod_head",
  "description": "Physically nod the robot's head up and down to show agreement or acknowledgment.",
  "expects_response": true,
  "response_timeout_secs": 5,
  "parameters": []
}
```

### B. `set_head_angles`
```json
{
  "type": "client",
  "name": "set_head_angles",
  "description": "Turn or tilt the robot's head. Neutral is yaw=0, pitch=0.",
  "expects_response": true,
  "response_timeout_secs": 5,
  "parameters": [
    {
      "id": "yaw",
      "type": "number",
      "description": "Horizontal angle in degrees (-45 left to 45 right, 0 center).",
      "required": true,
      "value_type": "llm_prompt",
      "dynamic_variable": "",
      "constant_value": ""
    },
    {
      "id": "pitch",
      "type": "number",
      "description": "Vertical tilt angle in degrees (0 level, 30-60 looking up).",
      "required": true,
      "value_type": "llm_prompt",
      "dynamic_variable": "",
      "constant_value": ""
    },
    {
      "id": "speed",
      "type": "number",
      "description": "Servo movement speed (100 to 500, default 180).",
      "required": false,
      "value_type": "llm_prompt",
      "dynamic_variable": "",
      "constant_value": ""
    }
  ]
}
```

### C. `set_led_color`
```json
{
  "type": "client",
  "name": "set_led_color",
  "description": "Set the robot's internal onboard RGB LED color (values 0 to 168).",
  "expects_response": true,
  "response_timeout_secs": 5,
  "parameters": [
    {
      "id": "red",
      "type": "number",
      "description": "Red intensity (0 to 168).",
      "required": true,
      "value_type": "llm_prompt",
      "dynamic_variable": "",
      "constant_value": ""
    },
    {
      "id": "green",
      "type": "number",
      "description": "Green intensity (0 to 168).",
      "required": true,
      "value_type": "llm_prompt",
      "dynamic_variable": "",
      "constant_value": ""
    },
    {
      "id": "blue",
      "type": "number",
      "description": "Blue intensity (0 to 168).",
      "required": true,
      "value_type": "llm_prompt",
      "dynamic_variable": "",
      "constant_value": ""
    }
  ]
}
```

---

## 5. Two-Persona Handoff Setup (`transfer_to_agent`)

1. Copy the **Agent ID** (`agent_...`) of both your Primary Agent and Secondary Agent into `.env`:
   ```env
   ELEVENLABS_AGENT_ID=agent_primary_id_here
   ELEVENLABS_SECONDARY_AGENT_ID=agent_secondary_id_here
   ```
2. On the **Primary Agent**, enable **System Tools → `transfer_to_agent`** and add a transfer target pointing to the **Secondary Agent** (trigger condition: *"When the user asks to switch languages or speak to the secondary agent"*).
3. On the **Secondary Agent**, enable **System Tools → `transfer_to_agent`** and add a transfer target pointing back to the **Primary Agent** (trigger condition: *"When the user asks to return to the primary agent or switch back to English"*).
4. When a transfer occurs mid-session, `bridge.py` automatically updates StackChan's onboard RGB LED (`Cyan (0, 140, 168)` for Primary → `Magenta (168, 50, 140)` for Secondary) and triggers a physical head nod.
