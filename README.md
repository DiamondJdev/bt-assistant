# BT

BT is a personal assistant for one person. You talk to it in a chat window, and it can see your calendar, your focus timer, your coding time and the notes it keeps about you. Its personality is loosely based on BT-7274, the robot from the game *Titanfall 2*.

BT answers through the subscriptions you already pay for. It runs Anthropic's `claude` program or OpenAI's `codex` program on your own machine, so there are no API keys and no per-message bills. Your conversations stay in a database on your own server.

The project is built for its owner and used by them every day. Anyone can read or run it, but nothing here is set up for several users.

## The parts

BT has a server, two apps that talk to it, and a VS Code extension that reports to the Mac app.

```mermaid
flowchart LR
    Mac["Mac app<br/>(apple/)"]
    Web["Browser client<br/>(server/bt/client/)"]
    VSCode["VS Code extension<br/>(editors/vscode/)"]
    Server["BT server<br/>(server/)"]
    DB[("Conversations,<br/>memories, files")]
    CLIs["claude or codex<br/>(your subscriptions)"]

    Mac <--> Server
    Web <--> Server
    VSCode -- "coding time" --> Mac
    Server --> DB
    Server --> CLIs
    Mac -. "development app only" .-> CLIs
```

| Part | What it does | Written in |
| --- | --- | --- |
| Server | Stores your conversations, remembers things about you, and runs a model to answer | Python, FastAPI, SQLite |
| Mac app | Chat, calendar, focus timer, coding time and project plans in one window | Swift, SwiftUI |
| Browser client | Chat from any device that can reach the server | Plain JavaScript |
| VS Code extension | Tells the installed Mac app which project you're coding on, never the contents | Plain JavaScript |

[How BT works](docs/DESIGN.md) follows one message through these parts and explains the main decisions.

## Try it

This gets you a server on your own computer and a chat in the browser. You need macOS or Linux, and:

- [uv](https://docs.astral.sh/uv/), which installs Python and the packages
- [Claude Code](https://docs.claude.com/en/docs/claude-code) (the `claude` command) and a Claude subscription

1. Sign in to Claude, if you haven't yet:

   ```sh
   claude auth login
   ```

2. Install the server's packages and create your settings file:

   ```sh
   cd server
   uv sync --python 3.14
   cp .env.example .env
   ```

   Every setting has a default, so you can leave `.env` as it is.

3. Start the server:

   ```sh
   uv run bt
   ```

4. Open <http://127.0.0.1:8080> and say hello. The first reply can take a few seconds, because BT starts `claude` for it.

If BT doesn't answer, open <http://127.0.0.1:8080/ready>. It says whether the database works and whether `claude` is installed and signed in.

BT refuses to start while `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `OPENAI_API_KEY` is set. A key would move you from your subscription to paying per message. Run `unset` on the one it names and start BT again.

### Run the Mac app

You need:

- macOS 14 or later on Apple silicon, and the full Xcode with Swift 6
- `git`, and Python 3.12 or later as `python3`
- steps 1 and 2 of [Try it](#try-it), because the app runs your signed-in `claude` too

Run these from the repository root, so `cd ..` first if you're still in `server/`:

1. In one terminal, start the development server. It uses port 8081 and its own data, apart from the server above:

   ```sh
   make server
   ```

2. In another terminal, build the Python runtime that goes inside the app. You repeat this only after changing Python code:

   ```sh
   make companion
   ```

3. Build and open the app:

   ```sh
   make run
   ```

The app that opens is called BT Dev. It connects to the development server by itself. To show your calendar, open **Settings › Services** in the app and choose **Allow access…**. BT Dev only reads it.

[Development](docs/DEVELOPMENT.md) covers the build modes, tests and troubleshooting.

## What works today

- Text chat through Claude or ChatGPT, chosen for each conversation. If one fails before it does anything, the server passes the message to the other, once you've [signed in to both](docs/SERVER.md#sign-in-to-codex).
- Conversations, memories and attached files that survive restarts and can be deleted. You can search conversations by title and message text. In BT Dev, a temporary chat is never saved.
- Calendar, focus timer and coding time in the Mac app. BT can read them. In the installed app it can also change your calendar and timer, with your approval.
- Longer jobs that run on the server while your Mac sleeps.
- An always-on server on a Raspberry Pi, reachable only over a private network.

Voice works only with a local model on a computer that runs one ([how to turn it on](docs/SERVER.md#local-models-and-voice)). There is no iPhone app yet. Some screens still show sample data; [Placeholders](docs/PLACEHOLDERS.md) lists them. The [roadmap](docs/ROADMAP.md) has what comes next.

## Find your way around

| I want to | Read |
| --- | --- |
| Look up a name, such as Firefly, BT Dev or Mac 11 | [Glossary](docs/GLOSSARY.md) |
| Understand how it works and why | [How BT works](docs/DESIGN.md) |
| Change a setting, or connect another agent | [Server reference](docs/SERVER.md) |
| Build, test or debug it | [Development](docs/DEVELOPMENT.md) |
| Work on the Mac app | [Mac app guide](apple/README.md) |
| Run it on a server full time | [Running BT on Firefly](docs/DEPLOYMENT.md) |
| See every document | [Documentation index](docs/README.md) |

Coding agents start with [AGENTS.md](AGENTS.md), which holds the rules for changing this repository.
