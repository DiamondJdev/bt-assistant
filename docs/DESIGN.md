# BT — Design

A voice-native assistant loosely based on BT-7274 from Titanfall 2, running with heavy providers
and ultra-thin consumers.

> I use my personal NixOS desktop to power this and I use my Macbook and iPhone as clients. Networking is handled via Tailscale on all devices.

## Decisions locked in

- **Compute**: text chat runs on my Claude subscription through the Claude Agent SDK.
  `BT_LOCAL=1` switches it to Ollama on the NixOS desktop, which voice requires.
  Neither one escalates to the other.
- **Scope, phase 1**: Desktop Hub Provider with thin MacOS Client, no external
  integrations (smart home, calendar, etc.) yet
- **Activation**: Three modes of activation:
  1. Wake Word: "Hey BT" and "BT" (I have two since just BT will likely unintentionally trigger often)
  2. Push-to-talk: Interface on clients to manually trigger BT instead of the wake word (think holding the power button on iPhones)
  3. Typed Text: All methods digest to text for cost/performance reasons, so this just bypasses the Speech to Text to Speech loop
- **Transcript**: Stored and served by server, clients simply stream to/from and render.

## Components

| Layer | Choice | Why |
| --- | --- | --- |
| Wake word | openWakeWord | Free, local, trainable custom wake word ("Hey BT") |
| STT | faster-whisper | Fast on GPU, good accuracy, easy Python API |
| LLM (default) | Claude through the `claude` CLI and Agent SDK | Runs on my subscription, so no per-token billing |
| LLM (local, `BT_LOCAL=1`) | Ollama, `qwen3:8b` by default | OpenAI-compatible API and ROCm compatible; voice uses it |
| TTS | Piper (v1), evaluate Kokoro-82M later | Fast, cheap, CLI-driven, easy to swap |
| Transcript store | SQLite | Zero-ops, one file, easy to inspect/back up, good enough for now |
| Clients | TBD | Out of scope for now, needs to be multi-platform and accessible via tailscale tunneling |

## Routing

`BT_LOCAL` picks one provider at startup: Claude when it's unset, Ollama when it's `1`. BT never escalates or falls back from one to the other. If Claude is signed out or out of usage, the reply says so. Every transcript still records which provider answered.

## Personality

`bt/personality/router.py` holds the system prompt attached to each message.
This will take tuning, so expect frequent changes.

> `SOUL.MD` modeled similar to OpenClaw and Hermes Agent approach?

## Open for phase 2+

- Tool/integration layer (system control, smart home, calendar) as
  LLM-callable functions once the conversational core is proven.
- Voice selection/tuning pass (Piper voice, or a designed/cloned voice).
