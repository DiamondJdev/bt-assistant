# Monorepo and macOS client plan

Goal: one repository for BT's backend, a native macOS app that is the home for all of the owner's productivity tools (BT, Pomodoro, calendar, coding tracker), and later an iOS app.

The app is a home for tools, and BT is one of them. The tool sidebar is the main view; BT opens as a pane and can see what the other tools know. Each tool works on its own before BT is connected. The app replaces Apple Calendar's interface, but events stay in EventKit so they keep syncing to Google and the owner's phone.

## Layout

```
bt-assistant/
  server/                 Python backend: bt/, tests/, nix/, pyproject.toml, uv.lock
  apple/
    BTKit/                Swift package shared by macOS and iOS: protocol types,
                          ChatSocket, ToolModule, context layer. Tested with `swift test`.
    BT.xcodeproj          thin app targets only
    BTMac/                MenuBarExtra, global hotkey, inbox watcher, Mac-only UI
  editors/vscode/         coding heartbeat extension
  docs/
```

Most Swift code goes in `BTKit` so the iOS app is mostly a new target, and so `.pbxproj` changes stay small. No project generator. The browser client stays in `server/bt/client/` until the Mac app covers what it does, then it is deleted. The wire protocol is defined twice, as Pydantic models and as matching `Codable` structs; shared schema codegen is not worth it for one owner.

## What the backend already covers

- Runs on a private NixOS host over Tailscale, with Ollama Qwen3 and optional OpenAI escalation. The tailnet is the access boundary, so the app needs no token.
- `OriginMiddleware` accepts requests with no `Origin` header, which is what a native client sends.
- History lives in SQLite on the server (`/sessions`, `/history`). The app only caches it.
- `turn_note` already carries per-turn facts on the latest user message so the system prompt stays cacheable. The app's context snapshot goes there.
- Server tools are declared with `@tool` and rendered as OpenAI JSON.

Phase 5 added `/chat/ws` for streaming text chat and client-supplied tools. The browser client still uses `POST /chat`.

Constraints for tool design:

- OpenAI-style function names must match `^[a-zA-Z0-9_-]+$`. Use `calendar_list_events`, not `calendar.list_events`.
- Qwen3 rarely chains a second tool call, so each tool returns everything an answer needs.
- Voice uses a separate Pipecat path. Client tools and snapshots reach text first; voice needs its own wiring.

## Phases

0. Repository restructure. Move the backend into `server/`, add Swift and editor ignores, update README, AGENTS.md and DEPLOYMENT.md. The NixOS host module's working directory becomes `<checkout>/server` in the same deploy.
1. App shell and `ToolModule` protocol. A tool sidebar in BTKit with BT as one entry. Every module declares its tools and snapshot fragment from the start, even though nothing reads them until phase 6.
2. Pomodoro. Menu bar countdown, `phase` and `endsAt` stored rather than ticked, local notifications, `FocusSession` logging, `focus_*` tools.
3. Calendar. Permission flow, day, week and month views, create and edit sheets, recurring edits (`EKSpan.thisEvent` and `.futureEvents`), live refresh on `.EKEventStoreChanged`, `calendar_*` tools. Test recurring edits against real class events early.
4. Global hotkey.
5. BT chat. Backend `/chat/ws` using the same conversation lease as `/chat`. Client sends `hello{tools}`, `message{text, context}` and `tool_result{id, ok, content}`. Server sends `delta`, `tool_call{id, name, args}`, `done{compute}` and `error`. Stream from Ollama, store each snapshot in a nullable `context` column on turns, and time out unanswered client tool calls. Then the chat pane: conversation list, streaming replies, SwiftData cache, server URL setting. This backend work touches no Swift and can run alongside phases 1 to 4.
6. Context layer. Snapshot fragments with priorities under a token budget of about 500 tokens, tool routing over the socket, approve or deny cards before any tool that changes data outside the app.
7. Coding tracker. VS Code extension, `inbox/*.jsonl` watcher, sessionizer, Swift Charts stats, `coding_*` tools.
8. Today view and events. Proactive event turns with a per-hour cap and quiet hours, start focus from an event, auto-tagging.
9. Voice in the Mac client over the existing `/voice/ws` wire format. The browser client stays, since the owner uses it on the iPhone.
10. UI Design, remastering the UI/UX of the app into a good-looking productive app. The user MUST provide design examples and screenshots for this step, do not build otherwise. 
11. Native iOS app, after the Mac app is finished. It reuses BTKit.

Later goals the owner described on October 20, 2026, not yet assigned to a design:

- Link a focus session to a calendar event and show the focused share of the event's block (for example 90%). Extends phase 8's "start focus from an event".
- A tool that answers "when am I most productive?" from focus history. Phase 6 or 8.
- Briefings such as "Start the day", "Help me choose today's work" and "Catch me up on X". Phase 8's Today view is the starting point.

## Progress

Phase 1 is complete as of October 20, 2026. `apple/BT.xcodeproj` runs the thin macOS app; `apple/BTKit` owns the tool sidebar, `ToolModule` contract and BT placeholder. Modules declare tool metadata and an optional snapshot. Argument schemas, execution and context budgeting remain in phases 5 and 6.

Verification: six package tests pass, Debug and universal Release builds succeed, and the running macOS app shows the selected BT pane and preserves selection when the sidebar is hidden and shown. Signing is ad-hoc for local development. No server connection or iOS app has been implemented.

Phase 2 is complete as of October 20, 2026. `apple/BTKit` has the Pomodoro module: a timer state machine that stores `endsAt`, a SwiftData `FocusSession` log, phase-end notifications, the pane with a now-playing card, five `focus_*` tool declarations and a one-line snapshot. `apple/BTMac` adds the menu bar countdown, the Music controller and the shared `ModelContainer`.

Verification: 30 package tests pass and the Debug build succeeds. In the running app, a one-minute work phase counted down in the menu bar label, completed, logged 60 seconds to today's total and waited at the short break. With Music closed, the card reported it and Music stayed closed. The notification and Music Automation prompts still need the owner to answer them before those paths can be checked.

Phase 3 is complete as of October 20, 2026. `apple/BTKit/Sources/BTKit/Calendar` holds the EventKit-backed `CalendarStore`, the `CalendarModule` with four `calendar_*` tool declarations and a next-event snapshot, and day, week and month views with quick create, an edit sheet and "this event" or "all future events" choices for repeating events. Subscribed calendars display as read-only.

Verification: 51 package tests pass across both modules and the Debug build succeeds. On October 20 the owner ran the recurring-edit check against a throwaway weekly series. Moving occurrence 2 with `.thisEvent` changed only that occurrence. Renaming occurrence 3 with `.futureEvents` changed 3 and 4 and left 1 and 2 alone. The harness was then removed. Hand checks of the views are still pending.

Phases 4 and 5 are complete as of October 20, 2026, from [the hotkey and chat design](../specs/2026-10-20-hotkey-and-chat-design.md) and [its plan](2026-10-20-hotkey-and-chat.md). ⌃⌥Space hides BT when its window is showing and otherwise brings it forward on Calendar. The server streams text chat over `/chat/ws` with client-supplied tools, a 30-second client tool timeout and a nullable `context` column on turns. The BT pane lists every conversation, including ones from the browser client, streams replies and takes its server address from Settings. The Mac sends no tools and no context yet; phase 6 adds both. There is no offline cache.

Verification: 118 Python tests and 68 package tests pass, and the Debug build succeeds. The hotkey and a chat session against a live server still need a hand check by the owner.

Phases 6 and 7 are complete as of October 20, 2026, from [the context and coding design](../specs/2026-10-20-context-and-coding-design.md), [the context layer plan](2026-10-20-context-layer.md) and [the coding tracker plan](2026-10-20-coding-tracker.md). They were built in parallel against a shared tool contract: `ToolDefinition` carries a JSON Schema and an approval flag, and `ToolModule.call` runs a tool. The Mac now sends a `hello` with every module's tools and a context string built from the snapshots in sidebar order, under a 2000-character budget. Pomodoro and Calendar tools run from chat. Their writes (`focus_start`, `focus_pause`, `focus_stop` and the three calendar writes) wait for an approval card, and the server waits 120 seconds for a client tool. A VS Code extension in `editors/vscode/` appends heartbeats to `~/.bt/inbox/`. The app ingests them, splits sessions after 15 minutes idle, and shows a Coding pane with a seven-day chart, two `coding_*` tools and a snapshot.

Verification: 135 package tests, 118 Python tests and 5 extension tests pass, and the Debug build succeeds. Still to check by hand: the approval cards and a live chat using the tools, calendar writes through EventKit (including repeating events and read-only calendars), and the extension end to end into the running app.

Phase 10 shipped as the Sand Grid redesign. For the order of what remains, including phases 8, 9 and 11, see [the roadmap](../../ROADMAP.md). See [the Apple client README](../../../apple/README.md) for build and test commands.

## Open questions

None open. The owner chose a 15-minute coding idle cutoff and Mac-only tracking for now; NixOS coding time comes later.
