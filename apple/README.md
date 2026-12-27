# Mac app guide

This page covers the installed BT app and the code behind it. `BTKit/` is a Swift package with nearly everything: screens, chat, timer, calendar and coding tracker. `BTMac/` is the thin app around it. [Development](../docs/DEVELOPMENT.md) has the build commands, and the [glossary](../docs/GLOSSARY.md) explains the names.

The app has two designs right now. The installed BT shows the older one, Sand Grid, which this page describes. BT Dev, which you get from `make run`, shows the new one, Mac 11. Its screens are in [the design folder](../design/mac-11/README.md).

In Sand Grid the app has five screens, picked from the header or with ⌘1 to ⌘5: Today, Focus, Code, Calendar and BT. Focus, Code and Calendar work without a server; chat needs the BT server. [PLACEHOLDERS.md](../docs/PLACEHOLDERS.md) lists what still runs on sample data. Voice comes [after Mac 11](../docs/ROADMAP.md#7-after-mac-11).

Press ⌃⌥Space from any app to bring BT up on Calendar. Press it again while BT's window is in front to hide BT. The shortcut is fixed. If another app already owns it, BT logs the failure and runs without it.

## Run

Requires macOS 14 or later and Xcode with Swift 6 support. Open `BT.xcodeproj`, select `BTMac` and press Run. The project uses ad-hoc signing for local development; distribution signing is not configured.

That builds BT Dev, because Xcode's Run button uses a debug build. From the repository root, this does the same:

```sh
make run
```

To build the installed BT, run `make build MODE=release` and open the `BT.app` it names.

The installed BT is sandboxed. BT Dev [isn't](../docs/DEVELOPMENT.md#bt-dev). BT asks for full calendar access the first time it launches. Pomodoro asks for permission to send notifications the first time a phase starts. It also asks to control Music (Automation) the first time it reads the playing track. The `com.apple.security.scripting-targets` entitlement limits it to Music's playback and library-read access groups. It requests outgoing network access to reach the BT server, and no microphone access yet.

If you denied a prompt, re-enable it under System Settings › Notifications › BT, or under System Settings › Privacy & Security › Automation or Calendars.

## BT chat

Set the server address under BT › Settings (⌘,). Use the HTTPS address from `tailscale serve`, or `http://127.0.0.1:8080` for a local server. There is no default and no token; until an address is set, the BT screen shows sample threads and a link to Settings.

The BT screen lists the 50 most recent conversations from the server, including ones started in the browser, and reloads the list when the app opens and after each reply. Selecting one shows its history. Replies stream over `/chat/ws` and render inline Markdown; each reply names the provider that answered it. If the connection drops, the next message reconnects.

BT can see and use the other modules. Each message carries a context string built from the modules' snapshots, in the order `BTMacApp` lists them, kept under 2000 characters; a snapshot that doesn't fit is left out whole and later, shorter ones can still go in. Every new connection starts with a `hello` frame that offers all module tools. Tools that change something (starting, pausing or stopping the timer, creating, changing or deleting events, and creating or updating a roadmap) show an approval card under the reply, and nothing happens until you press Approve. Deny tells BT you declined. The server waits up to 120 seconds for an answer; after that, or once the reply ends, the card disappears.

## Pomodoro

The timer runs 25-minute work blocks, 5-minute short breaks and a 15-minute long break after every fourth block. The app has no control for changing the durations yet. The app stores the time each phase ends, so the timer stays correct across sleep and relaunch. Phases don't advance on their own: a notification fires and the next phase waits for Start. Each completed work block, and any stopped block that ran for at least a minute, is saved as a `FocusSession` in the app's SwiftData store. The Focus screen shows today's total. The menu bar shows the countdown and keeps running after the main window is closed; its menu can start, pause, stop and reopen the window. The now-playing card controls whatever is already playing in Music and never opens Music. With nothing playing, it shows a sample track.

## Calendar

The Calendar screen reads and writes your calendars through EventKit, so it shows every calendar Apple Calendar knows about, including school and Google subscriptions. Events on subscribed calendars are read-only. You can grant or revoke access in System Settings under Privacy & Security, Calendars.

## Coding

The Code screen tracks time spent in VS Code on this Mac. Install the heartbeat extension as described in [`editors/vscode/README.md`](../editors/vscode/README.md). It records only the workspace folder name, the language and the time, never file paths or contents.

The extension appends heartbeats to `~/.bt/inbox/`. The app reads that folder at launch and whenever it changes, stores each heartbeat as a `CodingHeartbeat` in SwiftData and deletes the file. The sandbox allows this folder through the `com.apple.security.temporary-exception.files.home-relative-path.read-write` entitlement with `/.bt/inbox/`. A session ends after 15 minutes without a heartbeat or when the project changes, so reading and thinking time between edits counts. A session counts toward the day it started.

For the selected project, the screen shows this week's time, the streak, the weekly average, a heat grid of when you work on it, and its roadmap.

## Test

From the repository root:

```sh
make test SUITE=swift
```

This builds in the checkout's own folder under `/private/tmp`. Running `swift test` directly in a repository under `~/Documents` can fail while codesigning the test bundle with "resource fork, Finder information, or similar detritus not allowed".

Tests cover the screens' logic, the chat wire types and chat model, the Pomodoro state machine, the focus log totals, and the Pomodoro module's persistence, notifications, snapshot and tools. They also cover the context snapshot budget, tool routing and approvals in the chat model, calendar tool argument parsing and result lines, and the coding tracker's heartbeat parsing, sessions, inbox ingest, tools and snapshot. Calendar writes through EventKit are checked by hand. The tests do not launch the app. Test the VS Code extension with `node --test editors/vscode/*.test.mjs`. `BTKit` targets macOS 14 and iOS 17; there is no iOS app target yet.

## Add a module

Implement `ToolModule` in `BTKit` with a stable unique `id`, tool definitions and an optional snapshot. Add the instance to `chat.modules` in `BTMacApp.swift`; the array order sets whose snapshot gets the context budget first. The app's screens are separate from modules and live in `Screens/`. Keep macOS-only services in `BTMac`.

A `ToolDefinition` has a name, a description, a JSON Schema for its arguments and a `needsApproval` flag; set the flag on anything that writes. `ChatModel` offers every module's tools in `hello` and routes each `tool_call` to the module's `call(_:arguments:)`, which returns prose for the model or throws a `ToolError`. Keep the snapshot to a line or two, since earlier modules take the 2000-character budget first.
