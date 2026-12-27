# How BT works

This page follows one message through BT, then explains the decisions behind the design. The [glossary](GLOSSARY.md) explains the names.

## One message, from start to finish

There are two ways to answer a message. Which one runs depends on the app you use.

### Through the server

The browser client and the installed BT app work this way:

1. The app sends your text to the server over a WebSocket, `/chat/ws`. The installed BT also adds a short summary of your calendar, focus timer and coding time.
2. The server stores your message in its database. It then writes a *turn note*: the time, any saved memories that match your words, and the app's summary.
3. The server picks the provider this conversation uses, Claude or Codex, and passes it the message and the note. It keeps one live session open for each conversation, so the provider remembers what came before.
4. The reply arrives in pieces, and the server forwards each one to the app.
5. If the model wants to use a tool, the server runs it, or asks the installed BT to run it when it needs something on your Mac. A tool that changes something waits for your approval first.
6. When the reply is finished, the server stores it with the name of the provider that wrote it.

The code for one turn is in `server/bt/llm/turns.py`.

### On the Mac

BT Dev, the development app, works this way. It will replace the first way in the installed app:

1. The app asks the server to reserve the turn. The server stores your message and marks the conversation busy, so that no other device can answer it too.
2. The app runs `claude` or `codex` on the Mac, through a copy of BT's Python code inside the app.
3. When the reply is finished, the app sends it to the server and waits for a receipt.
4. If the connection drops, the app keeps the reply in a file and sends it again later. It never runs the model a second time for the same message.

Running on the Mac lets a chat work with files in a folder you pick, which a server elsewhere can't reach. [The Mac app's runtime](MAC-RUNTIME.md) has the details.

## What is stored where

| Data | Place |
| --- | --- |
| Conversations, jobs, approvals | One SQLite file on the server |
| Files you attach | A folder beside that database |
| Memories | Markdown files on the server, which you can read and edit |
| Calendar events | Your own calendars on the Mac. BT keeps no copy |
| Focus sessions, coding time | The Mac app's own database |
| Project roadmaps, focus goals, window settings | The Mac app's preferences |
| Your sign-ins | Wherever `claude` and `codex` keep them. BT never reads them |

## Decisions and their reasons

**Subscriptions, no API keys.** The owner already pays for Claude and ChatGPT. BT runs their official programs, which use those plans. It refuses to start when it finds an API key, because the programs would then bill for each message.

**The server owns the conversations.** Every device sees the same chats, and a phone or browser needs no storage of its own. The cost is that no chat can start while the server is unreachable.

**One server process.** The record of which conversation is busy lives in that process's memory. One person doesn't need more, and it avoids a second service to run.

**No login.** The server listens only on its own machine or a private Tailscale address. Being on the owner's private network is the permission to use it.

**Ask before changing things.** A model can read your calendar at any time, but it can't change it without a yes from you. Approvals are stored, so a restart doesn't lose them. After a crash BT checks whether an action already happened, and never runs it again on a guess.

**One provider can stand in for the other.** A usage limit on one plan shouldn't stop a chat. On the server, BT passes the message to the other provider if the first one failed before it wrote anything or used a tool. BT Dev never does that by itself. After a usage limit it offers you the other provider.

**SQLite.** It is one file, needs no upkeep and is simple to back up and look inside.

**Local models are optional.** With `BT_LOCAL=1`, everything goes to Ollama and nothing leaves the machine. Voice needs this mode. The Raspberry Pi can't run a useful model, so the live server has no voice.

**Personality in a text file.** `server/bt/personality/SOUL.md` describes how BT behaves. `system_prompt.py`, beside it, adds separate rules for spoken and written replies.

## The code

```text
server/             the server, in Python
  bt/gateway/       HTTP and WebSocket endpoints
  bt/llm/           providers, turns, sessions, handoff
  bt/transcript/    the database: conversations, branches, jobs, approvals
  bt/tools/         tools a model can use
  bt/companion/     entry point for the copy inside the Mac app
  bt/voice/         speech in and out, off by default
  bt/client/        the browser client
  bt/devui/         the developer page at /dev
  bt/personality/   SOUL.md and the system prompt
  tests/
apple/
  BTKit/            nearly all of the Mac app, as a Swift package
  BTMac/            the thin app around it
editors/vscode/     the VS Code extension
deploy/             the Kubernetes manifest for the live server
scripts/            what `make` runs
docs/  design/      these documents, and the mockups for the new Mac window
```

The [module table](../AGENTS.md#module-overview) goes file by file. It sits in the guide for coding agents, and is just as useful to people.

## Not decided yet

- Which wake word engine to use, if BT ever listens for "Hey BT".
- Which voice BT should have. Piper is the current one.
- How far BT should go into other systems, such as mail and smart home devices.
