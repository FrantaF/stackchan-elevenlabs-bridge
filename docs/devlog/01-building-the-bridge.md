# Devlog #1: My desk robot now talks to Claude, and nothing else

*4 December 2026 · Frantisek Friedl*

I used to run sales demos in German, and my German has gone rusty. So on Black Friday I bought a StackChan, a palm-sized desk robot with a face, two motors in its neck and a pair of microphones, and set out to turn it into a German conversation partner I can talk to between meetings.

Out of the box it sends everything you say to the manufacturer's cloud and answers with whichever model that cloud picks. I wanted it to talk to Claude instead, with a voice and personality I chose, and to send nothing anywhere I hadn't decided on. This is how that went.

<!-- TODO: add demo GIF, e.g. ![StackChan demo](../images/demo.gif) -->

## What I built

A small Python program on my laptop that sits between the robot and ElevenLabs, which runs the voice agent with Claude as the model.

- **The robot only talks to my laptop.** I patched three web addresses in its stock firmware so it asks my laptop where to connect instead of the vendor's servers. No code in the firmware changed, so the wake word, the animated face and the motors all still work.
- **The laptop translates.** The robot sends and expects compressed Opus audio in 60 ms chunks; ElevenLabs works with raw audio. The bridge converts in both directions and releases the reply at speaking pace, so the robot's small buffer doesn't overflow.
- **The face follows the conversation.** Claude tags its replies with an emotion from the list the firmware supports, and the bridge turns that into the matching expression, while stripping the tags from the on-screen subtitles.
- **Claude can move the robot.** It can nod, turn its head and change the LED colour, through a short list of tools I allow and with every value kept within a safe range.
- **Two tutors.** Two ElevenLabs agents with different personalities can hand the conversation to each other mid-session, and the robot changes its LED colour and nods so you can see who you're talking to.
  <!-- TODO: run a handoff and confirm the [HANDOFF] log line and LED change. If they don't fire, drop the LED/nod half of this sentence. -->

## Three things that surprised me

**1. I patched the wrong half of the firmware.** The robot has two firmware slots, so updates can be written to the inactive one. I backed up the chip, patched the first slot, flashed it, and the robot ignored my laptop completely. The serial log explained why: it had already received an update from the manufacturer, so it was booting from the *second* slot. The patch script now reads the boot record and works out the active slot itself.

**2. A reconnect loop ate my credits.** At one point ElevenLabs started closing new sessions as soon as they opened. The robot's firmware does what it's designed to do and reconnects immediately, which opened another session, which closed again, about once a second, until my credits were gone. The fix is a simple circuit breaker: one session at a time, and after any session that dies within 5 seconds, a 15-second pause before the bridge will accept the robot again.
<!-- TODO: confirm what actually caused ElevenLabs to close the sessions and add one sentence on it. -->

**3. The robot will reboot itself if you ask nicely.** The firmware exposes its hardware as tools an AI can call: head angles and LED colour, but also `reboot` and `upgrade_firmware`. Handing that list straight to an LLM would let one misheard sentence restart the robot. The bridge only allows three tools, gives Claude its own simpler versions of them, and clamps every angle and colour before anything reaches the hardware.

## How I built it

With a lot of AI help, and I'd rather say so than pretend otherwise. I made the architecture calls; AI wrote most of the first drafts of the code. The interesting part was how often it was confidently wrong:

- Copying code out of a chat kept silently stripping subdomains from URLs, so `api.elevenlabs.io` became `elevenlabs.io` and requests failed for no obvious reason. It happened four separate times.
- One refactor assigned to shared variables inside nested functions without declaring them, so the persona handoff crashed the first time it fired.
- A tidy-up made a helper function call itself instead of starting a task, which broke every session.
- A latency metric measured the gap between two events that always happen milliseconds apart, so it reported impressively low numbers that meant nothing.

Each one was caught by reading the code and testing on the real robot. That's the actual skill this project taught me: not writing every line, but knowing what to check.

## What it can't do yet

I kept the robot's own firmware almost untouched on purpose. It proves you can build on off-the-shelf hardware without maintaining a custom firmware build, but it sets two limits.

- **You can't interrupt it by voice.** In its standard listening mode, the robot stops sending microphone audio while it's speaking, because its speaker sits centimetres from the microphones. You can still cut it off by tapping the screen, which the bridge handles immediately. Real voice interruption would need the firmware's realtime listening mode and echo-cancellation tuning, which means building and maintaining my own firmware. That's a project of its own.
- **The thinking still happens in the cloud.** The robot no longer talks to the manufacturer, but speech recognition, Claude and the voice all run through ElevenLabs.

## What's next

- **A fully local option:** speech recognition, a local model and a local voice on the laptop, then a fair comparison of speed and quality against the cloud version.
- **Malayalam:** a second language tutor, once I've confirmed the voice pipeline handles it well.
- **Voice interruption:** a custom firmware build with realtime listening, if the first two go well.

## More detail

- [README](../../README.md): setup, including backing up and patching the firmware
- [Architecture](../architecture.md): how the bridge works, design decisions and limitations
- [ElevenLabs setup](../elevenlabs-setup.md): agent settings, prompts and tool definitions

The repo includes the firmware patch script, not patched firmware. Everything here was done on my own device; if you try it, back up your flash first.
