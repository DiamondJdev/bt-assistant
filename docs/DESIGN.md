# BT — Design

A voice-native assistant loosely based on BT-7274 from Titanfall 2, running with heavy providers
and ultra-thin consumers.

> BT runs on `firefly-pi`, a Raspberry Pi 5 in my Firefly cluster, and I use my Macbook and iPhone as clients. Networking is handled via Tailscale on all devices.

## Decisions locked in

- **Compute**: text chat runs on my subscriptions: Claude through the Claude Agent SDK,
  or ChatGPT through `codex app-server`. `BT_LOCAL=1` switches it to Ollama, which voice
  requires. The Pi doesn't run Ollama, so the live server has no voice. No API keys.
- **Scope, phase 1**: Desktop Hub Provider with thin clients. BT's own tools are memory
  and skills; the Mac app adds calendar and Pomodoro as client tools. No smart home yet.
- **Activation**: Three modes of activation:
  1. Wake Word (planned, not built yet): "Hey BT" and "BT" (I have two since just BT will likely unintentionally trigger often)
  2. Push-to-talk: Interface on clients to manually trigger BT instead of the wake word (think holding the power button on iPhones)
  3. Typed Text: All methods digest to text for cost/performance reasons, so this just bypasses the Speech to Text to Speech loop
- **Transcript**: Stored and served by server, clients simply stream to/from and render.

## Components

| Layer | Choice | Why |
| --- | --- | --- |
| Wake word (planned) | openWakeWord | Free, local, trainable custom wake word ("Hey BT") |
| STT | faster-whisper | Fast on GPU, good accuracy, easy Python API |
| LLM (default) | Claude through the `claude` CLI and Agent SDK | Runs on my subscription, so no per-token billing |
| LLM (`BT_PROVIDER=codex` or per conversation) | Codex through `codex app-server` (CLI 0.175.0) | Runs on my ChatGPT plan; Claude and Codex each fall back to the other |
| LLM (local, `BT_LOCAL=1`) | Ollama, `qwen3:8b` by default | OpenAI-compatible API and ROCm compatible; voice uses it |
| TTS | Piper (v1), evaluate Kokoro-82M later | Fast, cheap, CLI-driven, easy to swap |
| Transcript store | SQLite | Zero-ops, one file, easy to inspect/back up, good enough for now |
| Clients | Browser client at `/`, native macOS app (`apple/`) | Reached over Tailscale; iOS is still to come |

## Routing

With `BT_LOCAL=1`, every turn goes to Ollama and nothing falls back.

Otherwise each conversation stores its provider, Claude or Codex. `BT_PROVIDER` only sets it for new conversations. The switch beside the message box changes it, and a message that starts with "ask Codex" or "ask Claude" sends just that turn to the other one.

If the chosen provider fails before it writes anything, BT runs the same turn on the other subscription and says why. A usage limit or sign-out also moves the conversation to the other provider until you switch back. A failure after output has started is reported as an error. Every transcript records which provider answered.

## Personality

`bt/personality/SOUL.md` holds the personality, and `bt/personality/system_prompt.py` builds the system prompt from it, adding separate output rules for voice and text.
This will take tuning, so expect frequent changes.

> `SOUL.MD` modeled similar to OpenClaw and Hermes Agent approach?

## Open for phase 2+

- More integrations (system control, smart home) as LLM-callable tools.
- Voice selection/tuning pass (Piper voice, or a designed/cloned voice).
