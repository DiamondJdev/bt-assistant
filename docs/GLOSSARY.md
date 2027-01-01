# Glossary

Names used in this project, in alphabetical order within each group.

## Apps and machines

- **BT.** The assistant as a whole. Also the name of the installed Mac app, the one the owner uses every day.
- **BT Dev.** The Mac app you get from `make run`. It has its own data, settings and icon, so it can run beside the installed BT. New work appears here first. See [BT Dev](DEVELOPMENT.md#bt-dev).
- **BT Verify.** A throwaway copy of BT Dev with its own server and data. Agents use it to test a change without touching yours. See [verification copies](DEVELOPMENT.md#verification-copies).
- **Client.** Anything that talks to the server: the Mac app or the browser page.
- **Companion.** See *runtime*.
- **Dev UI.** A web page at `/dev` for developers that shows conversations as they happen. It's off by default. `BT_DEVUI=1` turns it on.
- **Firefly.** The owner's home cluster of Raspberry Pi computers. BT's live server runs on its first one, `firefly-pi`. In the app, "Send to Firefly" means "run this on the server".
- **Hub.** An older word for the BT server. You still see it in code and tests.
- **Owner.** The one person BT works for. The code and tests use this word for you.
- **Profile.** The ID of one installed copy of BT, so that the server can tell two Macs, or BT and BT Dev, apart.
- **Runtime.** The copy of BT's Python code inside the Mac app, also called the companion. It lets the app run `claude` and `codex` on the Mac. See [The Mac app's runtime](MAC-RUNTIME.md).

## Models

- **Claude, Codex.** The two model providers. BT runs the `claude` program from Claude Code, and the `codex` program from OpenAI. Codex uses a ChatGPT plan, so the app sometimes says ChatGPT.
- **CLI.** A program you run in a terminal. Here it means `claude` or `codex`.
- **Fallback.** Passing a message to the other provider because the first one failed before it said anything.
- **Handoff.** Giving a provider the part of a conversation that the other provider answered, so that it can carry on.
- **MCP.** Model Context Protocol, the common way to offer tools to a model. BT offers its tools at `/mcp`.
- **Ollama.** A program that runs models on your own computer. BT uses it with `BT_LOCAL=1`.
- **Provider.** What answers a message: Claude, Codex or Ollama.
- **Tool.** Something a model can ask BT to do, such as saving a memory or reading the calendar.

## Conversations

- **Approval.** Your yes or no before a tool changes something.
- **Branch.** One version of a conversation. Editing an earlier message starts a new branch and keeps the old one.
- **Check.** One run of a schedule. It posts a message in Inbox or stays silent.
- **Direct turn.** A turn that BT Dev runs on the Mac. The server still stores it.
- **Inbox.** The screen with everything that waits for your answer. On the server it is also one conversation that never ends, where BT posts each request and answers your messages. No screen shows that conversation yet.
- **Job.** Longer work that you send to the server. It runs there on its own and the answer appears in the chat. Each reply in Inbox is a short job of its own.
- **Lease.** The mark that a conversation is busy with a reply, so that a second one can't start.
- **Memory.** A short note that BT keeps about you, stored as a Markdown file.
- **Pitch.** An item in Inbox: something BT or another agent proposes and that you accept or decline. It has a small conversation of its own, and its text is also a message in Inbox.
- **Receipt.** The saved record that something happened. BT uses it to avoid doing the same thing twice after a lost connection.
- **Schedule.** Something BT does by itself at set times, once you accept it in Inbox. See [schedules](SERVER.md#schedules).
- **Session.** Two meanings. In the database and the API, a session is one conversation. In the provider code, it is the live `claude` or `codex` conversation that BT keeps open to answer it.
- **Skill.** A folder with instructions that a model can read when a task needs them.
- **Standing instructions.** What you do and don't want to hear about in Inbox. BT keeps them in the memory `inbox-instructions`.
- **Temporary chat.** A chat that BT never saves.
- **Transcript.** The stored messages of a conversation.
- **Turn.** One message from you and the reply to it. In the database, each of the two is a turn of its own.
- **Turn note.** Facts BT adds to a message before the model sees it, such as the time and matching memories.

## Mac app

- **Heartbeat.** One line that the VS Code extension writes to say you're coding on a project.
- **Mac 11.** The redesign of the Mac app, now being built. BT Dev shows it. The number is its place in the owner's list of Mac milestones and has nothing to do with macOS 11.
- **Library.** The memories and skills BT has, listed in Settings.
- **Module.** A part of the app that offers tools and a short summary to the model, such as the calendar or the focus timer.
- **Permission mode.** How much `claude` or `codex` may do in a folder without asking. See [permission modes](MAC-RUNTIME.md#chats-that-work-in-a-folder).
- **Sand Grid.** The older design, which the installed BT still shows until Mac 11 replaces it.

## Planning documents

- **R1 to R13.** Research questions for Mac 11, in the [research list](superpowers/specs/2026-12-20-mac-11-research.md).
- **T3.** T3 Code, another chat app whose ideas BT borrows. "T3 step 5" is a step in [that plan](superpowers/plans/2026-12-24-t3-code-adoption.md).
- **Triage.** A planned feature that keeps the owner's project notes in order. "Triage 3" is a step in [its specification](superpowers/specs/2026-12-07-project-triage-design.md).
- **Vault.** The owner's Obsidian notes, synced between the Mac and `firefly-pi`.

## Tools around the project

- **k3s, pod, manifest.** k3s is a small version of Kubernetes, which runs programs in containers. A pod is one running copy, and a manifest is the file that describes it.
- **Ship.** Build the server's image and roll it out to `firefly-pi`.
- **Syncthing.** A program that keeps a folder the same on two computers.
- **Tailscale, tailnet.** Tailscale connects your own devices in a private network, called a tailnet. The live server can be reached only from there.
