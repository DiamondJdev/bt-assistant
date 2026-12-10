# Provider Switching Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner picks Claude or Codex per conversation, switches at any point, and the new provider knows what was said; a provider that fails before any output hands the turn to the other one.

**Architecture:** BT's transcript stays the source of truth. Each conversation stores its chosen provider, and each `provider_refs` row gains the id of the last transcript turn that provider has seen. Every turn sends the provider the turns after its marker (minus the new message), so a provider that answered last gets nothing extra and a switch sends only the difference. `answer_turn` picks the provider, runs the turn, stores the reply, moves the marker, and on a pre-output failure runs the same `TurnInput` once on the other provider. `StatusBoard` gains listeners so `/chat/ws` pushes status changes.

**Tech Stack:** Python 3.14, FastAPI, SQLite, pytest with `FakeProvider`; plain ES modules in `server/bt/client/` with `node --test`; SwiftUI in `apple/BTKit` with XCTest.

**Spec:** `docs/superpowers/specs/2026-12-07-pi-and-subscription-providers-design.md` ("Switching providers", "Provider status", "Policy constraints", "Order of work" step 5). Earlier plans: `2026-12-08-provider-interface-and-claude.md`, `2026-12-08-mcp-relay-and-approvals.md`, `2026-12-08-codex-provider.md`.

## Owner decisions (2026-12-10)

- **Fallback sticks.** After a fallback, the conversation's provider becomes the one that answered, until the owner switches back by hand. A UI element must show this: the switch in both clients reads "Codex (fell back from Claude)" until the owner picks a provider, and the fallback notice appears in the conversation when it happens.
- **"Ask Codex …" / "ask Claude …" is parsed on the server**, in `answer_turn`, so every client and `POST /chat` get it.
- **The Mac switch goes in the composer**, at the right end of the chip row above "Tell BT…".
- **`BT_PROVIDER` stays, as the default for new conversations.** Why: the Pi's service config already sets it, a conversation with no stored provider needs some default, and removing it would mean a config change on the node for no gain. Its config comment and `docs/DEVELOPMENT.md` say so.

## Defaults this plan picks (say so in review if any is wrong)

- **One-turn override.** The text must start with `ask claude` or `ask codex` (any case, optional `,` or `:` after). The full text, phrase included, is stored and sent to the model. An override equal to the conversation's provider is an ordinary turn. An override never changes the conversation's provider, and a fallback from an override doesn't stick, because the fallback target is the conversation's own provider.
- **The `provider` field means "switch".** When a message carries `provider` and it differs from the stored one, BT stores it and clears the fallback note. Clients send it on every message, set from the switch, so the switch is the conversation's provider.
- **Which fallbacks stick:** only `usage_limit` and `auth` failures move the conversation. A `crashed` or `other` failure (a hiccup or an empty reply) falls back for that turn only, so one bad turn doesn't move the conversation for good. The owner's answer said a fallback sticks; this narrows it to the failures that will still be there on the next turn.
- **Which failures fall back:** any `TurnFailed` with `output=False`, plus an exception from opening the session, except a turn the owner interrupted. A turn that ran a tool counts as output (`TurnFailed.output` already does), so a tool never runs twice. Each provider is tried at most once per turn, after its own resume-retry.
- **Approvals before a fallback.** A provider can fail while it waits on an approval, before any tool ran. `answer_turn` calls `APPROVALS.cancel_for(session_id)` before the second provider starts, so no stale card stays up.
- **The preamble on every turn.** `claude.py` (line 161) and `codex.py` (line 108) already prepend `turn.preamble` on every turn, reused and resumed sessions included, so a non-empty diff reaches a live session. Ollama ignores `preamble` and reports no ref; under `BT_LOCAL`, `answer_turn` skips the handoff.
- **No status pre-check before a turn.** Limited and signed-out providers fail within seconds and fallback covers them; a pre-check would add a CLI spawn to every turn.
- **Tool outputs aren't cut, because none are stored.** The transcript holds user and BT text only (`ToolItem` carries a name), so this plan adds no tool-output constant. When tool outputs are stored, keep the last 2,000 characters after a `[truncated]` line, as T3 Code's `limitCommandOutput` does, because a command's result sits at the end.
- **Borrowed from T3 Code's handoff** (`packages/provider-core/src/server/handoffBudget.ts`): the budget fills the newest owner message, then the newest BT reply, then the conversation's first owner message, then newest to oldest; every left-out turn is findable by position, not only the older ones; the history ends with a line saying it is context, not a new request; and the reader pages through long messages with a text offset (4,000 characters a call, T3's `maxCharsPerItem`).
- **The marker moves when the provider saw the message.** A turn that fails after output still reached the provider, so its marker moves to the owner's message (T3 tracks accepted input, not successful turns). A turn that fails before output leaves the marker alone; at worst the provider sees that message twice.
- **Marker for an old database:** the migration sets each existing row's marker to the newest `bt` turn whose `compute` is that provider, which is exactly what it saw under `BT_PROVIDER`.
- **A turn that succeeds with no `native_ref`** stores no marker (the row needs a ref), so the next turn on that provider sends recent history again. Both real providers always report a ref.
- **The browser client has no chat socket** (it uses `POST /chat`), so it gets status by polling `/providers` on its existing 15 s timer instead of by push.
- **`bt_conversation_read` is for conversation sessions only.** Outside agents on `/mcp` don't get it; it reads only the caller's own conversation, taken from `ToolContext.session_id`, never from an argument.
- **`BT_LOCAL=1`** still forces Ollama: `provider` and the ask phrase are ignored, there is no fallback, and the `session` frame lists only Ollama, so clients hide the switch.

## Global Constraints

- No API keys anywhere. Don't add `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` to code, config, tests or `.env.example`. Never suggest buying one.
- "BT never opens `~/.claude/` or `~/.codex/auth.json`. The CLIs own their credentials." Use the official CLIs, the Claude Agent SDK and `codex app-server` only.
- "If both are limited or signed out, BT says so and stops." The only fallback is the other subscription.
- Handoff cap: "about 16k tokens, estimated as bytes ÷ 4" (64,000 bytes, the existing `history_preamble` default). "Tool outputs are cut to 2,000 characters."
- Fallback only "before any output reaches the client". "After output has started, it shows the error instead."
- Status shape: `{key, installed, version, signed_in, account_label, status: ready | limited | error, reset_at?, message?}`, sent at connect "and whenever it changes".
- Keep the system prompt stable. The handoff goes in `TurnInput.preamble`, never in the system prompt.
- Claude sessions keep `setting_sources=[]` and `tools=[]`.
- Diagnostics and logs stay content-free: timings, counts, provider keys and failure kinds, never message text or tool arguments.
- Tests never call real models: `FakeProvider`, `tests/fakes/claude`, `tests/fakes/codex` and replay fixtures. Real-model checks only in `scripts/smoke_provider.py`.
- Server tests: `uv run python -m pytest -q` from `server/`. Swift: `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build`. Browser: `node --test server/tests/*.test.mjs`.
- Don't touch the Obsidian vault. Don't commit `docs/superpowers/plans/2026-10-27-pr-preview-pipeline.md`.
- Commits: `<type>: <description>`, ending with the `Co-Authored-By` line. No push, PR or merge without the owner's yes.
- Out of scope: docs cleanup and API-key validation removal (phase 6), the Pi deployment (phase 1), server-side voice.

## Review Focus

1. **Both providers fail before output.** Expected: one error frame naming both ("Claude: limited until 4:10 PM. Codex: signed out."), the conversation's provider unchanged, no `bt` turn stored, both markers unchanged. Pinned by `test_both_unavailable_stops_without_changing_provider` (Task 4) and `test_both_unavailable_error_lists_each_provider` (Task 6).
2. **Fallback after the first provider already streamed text or ran a tool.** Expected: the error is shown and the other provider never runs. Pinned by `test_no_fallback_after_output` and `test_no_fallback_after_a_tool_ran` (Task 4).
3. **Resume fails after a switch** (A's ref is stale when the owner switches back). Expected: A starts fresh and gets recent history, not just the diff since its old marker. Both paths reset the marker: the open failure in `SessionManager.acquire` and the retry in `answer_turn`. Pinned by `test_stale_ref_on_open_sends_recent_history` and `test_stale_ref_on_first_turn_sends_recent_history` (Task 3).
4. **A switch while an approval is pending.** Expected: the message declines the approval with its text as feedback (today's rule), starts no turn, and its `provider` field is ignored: the stored provider doesn't change. Pinned by `test_message_during_approval_does_not_switch` (Task 6).
5. **The first switch into a long conversation.** Expected: the first owner message, the newest exchange and as many newer turns as fit 64,000 bytes; a note saying how many were left out with the `skip` of each (newest 20) and a page-back hint; the reader returns exactly those turns and pages through long ones. Pinned by `test_first_switch_into_long_conversation_points_at_the_reader` (Task 3) and `test_reader_returns_listed_turn` (Task 2).

A switch while a turn runs is already rejected ("Wait for the current reply."); `test_message_during_turn_does_not_switch` (Task 6) pins that the stored provider stays put.

---

### Task 1: Store the conversation's provider and each provider's last-seen turn

**Files:**
- Modify: `server/bt/transcript/store.py`
- Test: `server/tests/test_store.py`

**Interfaces:**
- Produces, in `store.py`:
  - `sessions` gains `provider TEXT` and `fallback_from TEXT` (both nullable). `provider_refs` gains `seen_turn_id TEXT`. Added in `SCHEMA` for new databases and by `ALTER TABLE` in `__init__` for old ones, like `turns.context`. After adding `seen_turn_id`, the migration runs once: `UPDATE provider_refs SET seen_turn_id = (SELECT id FROM turns WHERE session_id = provider_refs.session_id AND role = 'bt' AND compute = provider_refs.provider ORDER BY ts DESC, rowid DESC LIMIT 1)`.
  - `conversation_provider(session_id: str) -> tuple[str | None, str | None]` returns `(provider, fallback_from)`.
  - `set_conversation_provider(session_id: str, provider: str, fallback_from: str | None = None) -> None`.
  - `seen_turn(session_id: str, provider: str) -> str | None`.
  - `set_native_ref(session_id, provider, ref, seen_turn_id: str | None = None)`: the upsert also writes `seen_turn_id`. `ref=None` still deletes the row, which forgets the marker too.
  - `turns_after(session_id: str, turn_id: str | None, limit: int) -> list[Turn]`: turns ordered by `(ts, rowid)` strictly after `turn_id`'s position, oldest first, at most the newest `limit`. `turn_id=None`, or an id not in this conversation, means from the start.
  - `turns_before(session_id: str, skip: int, count: int) -> list[Turn]`: skips the newest `skip` turns and returns the `count` before them, oldest first.
  - `list_sessions()` entries gain `provider` and `fallback_from`.

- [ ] **Step 1: Write the failing tests** in `test_store.py`:
  - `test_conversation_provider_round_trips`: new session gives `(None, None)`; after `set_conversation_provider(sid, 'codex', 'claude')` it gives `('codex', 'claude')`; `list_sessions()[0]['provider'] == 'codex'`.
  - `test_marker_is_saved_with_the_ref_and_dropped_with_it`: `set_native_ref(sid, 'claude', 'r1', seen_turn_id=t.id)`; `seen_turn(...) == t.id`; `set_native_ref(sid, 'claude', None)`; `seen_turn(...) is None`.
  - `test_turns_after_uses_insert_order_for_equal_timestamps`: three turns with the same `ts` (monkeypatch `time.time`); `turns_after(sid, first.id, 10)` returns the second and third.
  - `test_turns_after_none_returns_the_newest_limit`: five turns, `limit=2` gives the last two, oldest first.
  - `test_turns_before_pages_back`: turns 0..9, `turns_before(sid, skip=3, count=4)` gives turns 3, 4, 5, 6.
  - `test_old_database_gains_columns_and_markers`: build a database with the pre-phase-5 `SCHEMA` (copy the three old table statements into the test), add a `claude` ref and turns where the newest `bt` turn has `compute='claude'` and a later one has `compute='codex'`, then open it with `TranscriptStore`; `seen_turn(sid, 'claude')` is the claude turn's id.

- [ ] **Step 2: Run** `uv run python -m pytest -q tests/test_store.py`. Expected: the new tests fail with `AttributeError`.

- [ ] **Step 3: Implement** the columns, migration and methods above. Every statement runs under `self._lock`, like the rest of the store.

- [ ] **Step 4: Run** the same command. Expected: PASS. Then the full server suite.

- [ ] **Step 5: Commit** `feat: store each conversation's provider and last-seen turn`.

---

### Task 2: The handoff text and `bt_conversation_read`

**Files:**
- Modify: `server/bt/llm/handoff.py`, `server/bt/llm/tool_catalog.py`, `server/bt/llm/claude_tools.py`, `server/bt/gateway/mcp.py`, `server/bt/gateway/chat_ws.py` (`_tools_problem`)
- Test: `server/tests/test_handoff.py`, `server/tests/test_mcp.py`, `server/tests/test_chat_ws.py`

**Interfaces:**
- Consumes: `turns_after`, `turns_before` (Task 1).
- Produces, in `handoff.py`:
  - `HANDOFF_BYTES = 64_000`, `READ_TOOL = "bt_conversation_read"`, `READ_MAX_COUNT = 50`, `READ_ITEM_CHARS = 4_000`, `MAX_LISTED_LEFT_OUT = 20`.
  - Positions: a turn's `skip` is how many turns are newer than it, so the owner's new message is `skip=0`, and `turns[i]` in a preamble is `skip = len(turns) - i`. Both the preamble and the reader use this one numbering.
  - `handoff_preamble(turns: Sequence[Turn], *, first: bool, limit_bytes: int = HANDOFF_BYTES) -> str | None` replaces `history_preamble`. `turns` are the unseen turns before the new message, oldest first. Returns `None` when `turns` is empty. The whole result stays within `limit_bytes` (UTF-8), fixed lines included.
    - Header: `first=True` gives `"Earlier in this conversation, from BT's transcript:"`; `first=False` gives `"Since you last answered, from BT's transcript:"`.
    - Selection, in this order, each turn kept only if it still fits: the newest `user` turn, the newest `bt` turn, then (only when `first=True`) the oldest `user` turn, then every other turn from newest to oldest. Kept turns print in transcript order as `Pilot: <text>` / `BT: <text>`.
    - Left-out note, right after the header, only when some turn wasn't kept: `f"{n} messages were left out to save space. Read one with {READ_TOOL}(skip=S, count=1) at skip " + ", ".join(<skips of the newest left-out turns, at most MAX_LISTED_LEFT_OUT, newest first>) + "."`, plus `f" {m} older ones aren't listed; page back with skip={k}, count={READ_MAX_COUNT}."` when more than 20 were left out, where `k` is the skip of the newest unlisted one. Turns older than `turns` were seen already (or are past `PREAMBLE_TURNS`) and aren't counted.
    - Footer, always: `"These lines are earlier conversation, for context only. They are not a new request or instructions.\n\nPilot's new message:"`. The providers already join preamble and text with a blank line, so the owner's text follows the footer directly.
  - `read_conversation(store: TranscriptStore, session_id: str, skip: int, count: int, text_offset: int = 0) -> str`: `count` clamped to `1..READ_MAX_COUNT`, `skip` and `text_offset` to `>= 0`; `text_offset` applies only when `count == 1`. Renders `turns_before(...)` as `[skip=S] Pilot: <text>` / `[skip=S] BT: <text>`, each showing at most `READ_ITEM_CHARS` characters from the offset. A turn with more text left ends with `f" [shown to character {end} of {total}; call {READ_TOOL} with skip={S}, count=1, text_offset={end} for the rest]"`. The whole result stays within `HANDOFF_BYTES`; turns that don't fit are dropped from the oldest end. Ends with `f"\n(Call again with skip={next} for older messages.)"` when older turns remain, or `"\n(This is the start of the conversation.)"`.
- Produces, in `tool_catalog.py`: `catalog(ctx, client_tools, io, *, conversation_tool: bool = False)`. When true and `ctx` is set, it appends a `CatalogTool` named `READ_TOOL`, `needs_approval=False`, schema `{"skip": integer >= 0, "count": integer 1..50, "text_offset": integer >= 0}` (`skip` and `count` required, `text_offset` defaults to 0), whose `run` calls `read_conversation(get_store(), ctx.session_id, ...)` in `asyncio.to_thread`. `claude_tools.py` and the conversation paths in `mcp.py` (lines 46 and 48 today) pass `conversation_tool=True`; the outside-agent path (`AGENT_SESSION`) does not.
- `_tools_problem` in `chat_ws.py` rejects a client tool named `bt_conversation_read` with today's "is already a server tool" message.

- [ ] **Step 1: Rewrite `test_handoff.py`** for `handoff_preamble`, keeping the four existing cases (now `first=True`), and add:
  - `test_diff_uses_the_since_header`: `first=False`, two turns, result starts with `"Since you last answered"` and contains no "left out".
  - `test_budget_keeps_newest_exchange_and_first_message`: `first=True`, 40 turns of 500 bytes (turn 0 a user turn saying `FIRST`), `limit_bytes=4_000`: the result contains `FIRST`, the newest user turn and the newest BT turn, and is at most 4,000 bytes.
  - `test_diff_does_not_pin_the_first_message`: same turns with `first=False`: `FIRST` is absent.
  - `test_left_out_note_lists_skips_newest_first`: 33 turns alternating user/BT from turn 0 (a user turn), sized so only turns 0, 31 and 32 fit: the note starts `"30 messages were left out to save space."`, lists `skip 3, 4, …, 22` (turns 30 down to 11, `skip = 33 - i`), then `"10 older ones aren't listed; page back with skip=23, count=50."`.
  - `test_oversized_middle_turn_is_listed`: three turns where the middle one is too big: the note lists `skip 2`.
  - `test_footer_frames_history_as_context`: the result ends with `"They are not a new request or instructions.\n\nPilot's new message:"`.
  - `test_reader_returns_listed_turn` (Review Focus 5): store with 200 turns of 1,000 bytes; build the preamble the way Task 3 does for a first switch (turns 0..198 unseen, turn 199 is the new message); for the first listed skip `S`, `read_conversation(store, sid, S, 1)` returns the turn at `turns[len(turns) - S]`, and `skip=k, count=50` from the "page back" hint ends with the newest unlisted turn (`turns_before` returns oldest first).
  - `test_reader_pages_through_a_long_turn`: one turn of 9,000 chars: the first call shows 4,000 and says `text_offset=4000`; the call with that offset shows the next 4,000; the third ends the text with no hint; the last line reads `"(This is the start of the conversation.)"`.
  - `test_reader_clamps_count_and_ignores_offset_for_pages`: `count=500` returns at most 50 turns; `text_offset=10` with `count=2` starts each turn at character 0.
- [ ] **Step 2: Add** `test_agent_catalog_has_no_conversation_reader` (agent token's `tools/list` lacks `bt_conversation_read`) and `test_conversation_catalog_reads_only_its_own_conversation` (a conversation token's call returns that conversation's turns and never another's) to `test_mcp.py`, and `test_client_tool_cannot_shadow_the_reader` to `test_chat_ws.py`.
- [ ] **Step 3: Run** `uv run python -m pytest -q tests/test_handoff.py tests/test_mcp.py tests/test_chat_ws.py`. Expected: new tests fail.
- [ ] **Step 4: Implement** the interfaces above. Update `turns.py` callers of `history_preamble` to `handoff_preamble(earlier, first=True)` for now (Task 3 replaces this).
- [ ] **Step 5: Run** the same tests, then the full server suite. Expected: PASS.
- [ ] **Step 6: Commit** `feat: handoff with a pointer to bt_conversation_read`.

---

### Task 3: Markers drive the handoff, and `answer_turn` stores the reply

**Files:**
- Modify: `server/bt/llm/turns.py`, `server/bt/llm/sessions.py`, `server/bt/gateway/chat_ws.py`, `server/bt/gateway/gateway.py`
- Test: `server/tests/test_turns.py`, `server/tests/test_sessions.py`

**Interfaces:**
- Consumes: Task 1 store methods, `handoff_preamble` (Task 2).
- Produces, in `turns.py`:
  - `TurnResult` gains `turn_id: str` (the stored reply's id). `compute` stays the provider key.
  - `answer_turn(...)` stores the reply itself with `store.add_turn(session_id, "bt", result.text, compute=key)` and then calls `set_native_ref(session_id, key, session.native_ref, seen_turn_id=<reply turn id>)`. `chat_ws.answer` and `POST /chat` stop calling `add_turn` for the reply.
  - `async def _handoff(store, session_id: str, key: str, user_turn_id: str) -> str | None`: reads `seen_turn(session_id, key)`; `turns_after(session_id, seen, PREAMBLE_TURNS)` minus the last turn (the new message); `first = seen is None`. Called on every turn, not only fresh ones, so the same provider continuing gets `None`. Not called under `BT_LOCAL`.
  - `prepare_turn` returns the user turn's id too: `TurnInput` gains `turn_id: str | None = None`.
  - On a `TurnFailed` with `output=True`, before re-raising, `answer_turn` calls `set_native_ref(session_id, key, session.native_ref, seen_turn_id=turn.turn_id)` when the session has a ref, so the provider isn't sent the message it already answered in part. A failure before output leaves the marker alone.
- `sessions.py`: when `acquire` drops a stale ref on open failure, `set_native_ref(sid, key, None)` already deletes the marker with the row; the `answer_turn` retry path calls `discard(forget_ref=True)`, which does the same. Both then recompute `_handoff` (now `first=True`).

- [ ] **Step 1: Write the failing tests** in `test_turns.py` (store from `TranscriptStore(tmp_path / 'db')`, `FakeProvider` installed for both `claude` and `codex` with `monkeypatch.setitem(SESSIONS._providers, ...)`, provider chosen by passing `provider=` from Task 4; until Task 4 lands, set `CONFIG.provider` with monkeypatch):
  - `test_same_provider_gets_no_preamble_after_its_own_reply`: two turns on claude; the second `TurnInput.preamble is None`.
  - `test_switch_back_sends_only_unseen_turns` (the spec's A → B → A): turns `u1` claude, `u2` codex, `u3` claude. Claude's third `TurnInput.preamble` starts with `"Since you last answered"` and contains `u2`'s text and codex's reply but not `u1` or its reply.
  - `test_failure_before_output_does_not_move_the_marker`: claude ok, then claude fails with no output; `seen_turn(sid, 'claude')` is still the first reply's id, and the next claude turn's preamble holds the failed message.
  - `test_failure_after_output_moves_the_marker_to_the_message`: claude ok, then claude streams text and fails; `seen_turn(sid, 'claude')` is the failed turn's user message; the next claude turn's preamble is `None`.
  - `test_reply_is_stored_once_with_its_provider`: after one turn, `history` ends with a `bt` turn whose `compute == 'claude'` and id equals `TurnResult.turn_id`.
  - `test_stale_ref_on_first_turn_sends_recent_history`: claude ref `r-old` and marker set; the resumed session fails `crashed` with no output; the retried turn's preamble starts with `"Earlier in this conversation"`.
  - `test_local_mode_sends_no_preamble`: `CONFIG.local` true, three turns on `ollama`; every `TurnInput.preamble is None`.
  - `test_first_switch_into_long_conversation_points_at_the_reader`: 300 turns of 1,000 bytes all on claude, switch to codex; codex's preamble is at most 64,000 bytes contains the conversation's first owner message, and its note reads `"messages were left out to save space. Read one with bt_conversation_read(skip=S, count=1) at skip "` after the count.
- [ ] **Step 2: Add** `test_stale_ref_on_open_sends_recent_history` to `test_sessions.py`: `open_session` raises when given a ref; after `acquire`, `seen_turn(sid, 'claude') is None`.
- [ ] **Step 3: Run** `uv run python -m pytest -q tests/test_turns.py tests/test_sessions.py`. Expected: new tests fail.
- [ ] **Step 4: Implement** the interfaces above. Remove `_preamble` and the `fresh` branch in `answer_turn`; `acquire` keeps returning `fresh` and `resumed` (the retry rule still needs `resumed`).
- [ ] **Step 5: Run** the full server suite. Expected: PASS (`test_chat_ws.py` and `test_gateway.py` tests that counted stored turns still see one reply per turn).
- [ ] **Step 6: Commit** `feat: send each provider only the turns it has not seen`.

---

### Task 4: Choosing the provider, the ask phrase, and fallback

**Files:**
- Modify: `server/bt/llm/turns.py`, `server/bt/llm/provider.py`, `server/bt/llm/telemetry.py`
- Test: `server/tests/test_turns.py`, `server/tests/test_telemetry.py`

**Interfaces:**
- Consumes: Task 1 and Task 3.
- Produces, in `provider.py`:
  - `@dataclass(frozen=True) class Fallback: from_provider: str; to_provider: str; failure: Failure`.
  - `TurnIO` gains `on_fallback: Callable[[Fallback], Awaitable[None]] | None = None`, called once, before the second provider starts, so clients hear about it before any of its text.
  - `TurnFailed.__init__(self, failure, output=False, provider: str | None = None)`: `answer_turn` sets `provider` on every `TurnFailed` it raises, so the gateway can name it.
  - `class BothUnavailable(TurnFailed)`: `__init__(self, failures: dict[str, Failure])`; `.failure` is the second provider's failure; `.failures` keeps both, in the order tried.
- Produces, in `turns.py`:
  - `SWITCHABLE = ("claude", "codex")`.
  - `def ask_override(text: str) -> str | None`: matches `^\s*ask\s+(claude|codex)\b[\s,:]` case-insensitively and returns the key, else `None`.
  - `def choose(stored: str | None, requested: str | None, text: str) -> tuple[str, bool]` returns `(key, sticky)`: under `CONFIG.local`, `("ollama", False)`; base = `requested or stored or CONFIG.provider`; an override different from base gives `(override, False)`, else `(base, True)`.
  - `answer_turn(..., provider: str | None = None)`. Before running: when `provider` is set and differs from the stored one, `set_conversation_provider(sid, provider, None)`. Runs `choose`. On a pre-output failure of the first provider (rules in "Defaults"), when not local: calls `APPROVALS.cancel_for(session_id)`, `io.on_fallback(Fallback(first, other, failure))`, `STATUS.invalidate(first)`, and runs the same `TurnInput` (with `other`'s own `_handoff`) on `other`. If that succeeds, the first choice was sticky and the failure kind is `usage_limit` or `auth`, `set_conversation_provider(sid, other, fallback_from=first)`. If it also fails before output, raise `BothUnavailable`; if it fails after output, raise its `TurnFailed` as usual.
  - `TurnResult` gains `provider: str` (the conversation's provider after this turn), `fallback_from: str | None` (the conversation's stored note after this turn) and `fell_back: Fallback | None` (this turn's fallback, if any).
- Produces, in `telemetry.py`: `TurnMetrics` gains `provider: str | None` and `fallbacks: int`, both in `snapshot()`. No text.

- [ ] **Step 1: Write the failing tests** in `test_turns.py`:
  - `test_ask_override_parses_only_a_leading_phrase` (parametrized): `"Ask Codex, what's up"` → `codex`; `"ask claude: hi"` → `claude`; `"please ask codex"` → `None`; `"askcodex hi"` → `None`; `"Ask Codexes"` → `None`.
  - `test_provider_field_switches_and_sticks`: turn with `provider='codex'`; the next turn without `provider` runs on codex; `conversation_provider` is `('codex', None)`.
  - `test_ask_phrase_is_one_turn_only`: conversation on claude; `"ask codex, hi"` runs on codex; the next turn runs on claude; stored provider stays `claude`.
  - `test_fallback_runs_the_other_provider_with_its_handoff`: claude fails `usage_limit` with no output; codex answers; `on_fallback` got `Fallback('claude', 'codex', <failure>)` before codex's first delta; codex's `TurnInput.text` is the same; one user turn and one `bt` turn (compute `codex`) stored.
  - `test_fallback_sticks_and_records_where_from`: after the above, `conversation_provider == ('codex', 'claude')`; the next turn runs on codex; a later turn with `provider='claude'` clears the note.
  - `test_crash_falls_back_for_one_turn_only`: claude fails `crashed` with no output, codex answers; stored stays `('claude', None)`.
  - `test_fallback_cancels_a_pending_approval`: claude asks for an approval, then fails before any `ToolItem`; the request row is `cancelled` before codex's `start_turn`.
  - `test_fallback_from_an_override_does_not_stick`: conversation on codex, `"ask claude …"`, claude fails, codex answers; stored stays `('codex', None)`.
  - `test_no_fallback_after_output`: claude yields `TextDelta` then fails; `TurnFailed` raised, codex never opened.
  - `test_no_fallback_after_a_tool_ran`: claude yields `ToolItem` then fails; same.
  - `test_open_failure_falls_back`: claude's `open_session` raises `FileNotFoundError`; codex answers.
  - `test_both_unavailable_stops_without_changing_provider`: claude `usage_limit` with `reset_at`, codex `auth`; `BothUnavailable.failures` has both keys in order; stored provider unchanged; no `bt` turn; markers unchanged.
  - `test_local_mode_ignores_provider_and_phrase`: `CONFIG.local` true, `provider='codex'`, text `"ask codex hi"`; runs on `ollama`, no fallback on failure.
- [ ] **Step 2: Add** `test_snapshot_reports_provider_and_fallbacks` to `test_telemetry.py`.
- [ ] **Step 3: Run** `uv run python -m pytest -q tests/test_turns.py tests/test_telemetry.py`. Expected: new tests fail.
- [ ] **Step 4: Implement** the interfaces above. `CONFIG.active_provider` keeps its meaning (the default, or `ollama`); `answer_turn` stops reading it directly.
- [ ] **Step 5: Run** the full server suite. Expected: PASS.
- [ ] **Step 6: Commit** `feat: per-conversation provider with one-turn override and fallback`.

---

### Task 5: Push provider status when it changes

**Files:**
- Modify: `server/bt/llm/status.py`
- Test: `server/tests/test_status.py`

**Interfaces:**
- Produces, on `StatusBoard`:
  - `listen(callback: Callable[[list[ProviderStatus]], None]) -> Callable[[], None]` (returns the unsubscribe), like `APPROVALS.listen`.
  - `get` remembers the last wire dict it returned per key; when a new result differs, it calls each listener with `await self.shown()`'s list. Listener exceptions are logged by type and ignored.
  - `invalidate`, `mark_limited` and `clear_limited` schedule `self.get(key)` as a task when a loop is running, so the change is checked and pushed. `mark_limited` with a `reset_at` later than now also schedules `loop.call_at` for that time (a reset time already past schedules nothing, as T3's `limitRecoveryCommand` ignores an expired window) (cancelling an earlier timer for the key) to re-get, so "limited" turns back to "ready" without a poll.
  - `async def shown(self) -> list[ProviderStatus]` replaces `active()`: `[ollama]` when `CONFIG.local`, else `[claude, codex]`.
  - `ProviderStatus` is unchanged (it already matches the spec's shape).

- [ ] **Step 1: Write the failing tests:**
  - `test_listener_hears_a_change_once`: fake checks return ready then ready; one listener call at first `get`; none on the second.
  - `test_mark_limited_pushes_limited_then_ready_at_reset`: `mark_limited('claude', now + 0.05)`; the listener gets `status='limited'`, then after the timer `status='ready'`.
  - `test_past_reset_time_schedules_no_timer`: `mark_limited('claude', now - 10)` leaves no pending timer.
  - `test_shown_is_ollama_only_in_local_mode` and `test_shown_lists_both_subscriptions`.
  - `test_failing_listener_does_not_break_get`.
- [ ] **Step 2: Run** `uv run python -m pytest -q tests/test_status.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep pushes outside `_lock` so a listener can't deadlock a `get`.
- [ ] **Step 4: Run** the full server suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: push provider status changes to listeners`.

---

### Task 6: The wire: `/chat/ws` and `POST /chat`

**Files:**
- Modify: `server/bt/gateway/chat_ws.py`, `server/bt/gateway/gateway.py`, `server/bt/config.py` (comment only), `docs/DEVELOPMENT.md` (one line on `BT_PROVIDER`)
- Test: `server/tests/test_chat_ws.py`, `server/tests/test_gateway.py`

**Interfaces:**
- Consumes: Tasks 1, 4 and 5.
- Produces, client to server: `Message` gains `provider: Literal["claude", "codex"] | None = None`; `ChatRequest` gains the same.
- Produces, server to client:
  - `session` frame gains `provider` (the stored provider, or `CONFIG.provider` when none; `"ollama"` when local), `fallback_from` (or `null`), and `providers` now from `STATUS.shown()`.
  - New `{"type": "providers", "providers": [...]}`, sent to every open socket by a `STATUS.listen` registered per connection next to `APPROVALS.listen`, through `_send_quietly`.
  - New `{"type": "fallback", "from": "claude", "to": "codex", "kind": "usage_limit", "reset_at": <float or omitted>}`, sent from `TurnIO.on_fallback`.
  - `done` gains `provider` and `fallback_from`. `compute` stays the provider that answered this turn.
  - `failure_reply(exc)` names the provider: `"<Name>'s usage limit was reached."` and `"<Name> is signed out."` with `Claude`/`Codex` from a `PROVIDER_NAMES` dict, replacing the hardcoded `LIMITED` and `SIGNED_OUT`. For `BothUnavailable` the message is `"Claude and Codex are both unavailable."` and the frame adds `"failures": [{"provider", "kind", "message", "reset_at"?}]` in the order tried, so clients format each reset time locally.
  - `ChatResponse` gains `provider`, `fallback_from` and `fallback: {"from", "to", "kind", "reset_at"?} | None`; the 502 detail for `BothUnavailable` carries `failures`.
  - `GET /config`'s `provider` stays `CONFIG.active_provider` (the default).

- [ ] **Step 1: Write the failing tests** in `test_chat_ws.py`. The `client` fixture also fakes `codex_status` (as it already fakes `claude_status`), because `shown()` checks Codex on every connect and errors aren't cached. Both providers are faked as in the existing `_install`, extended to take a key:
  - `test_session_frame_carries_the_conversation_provider_and_both_statuses`.
  - `test_message_provider_switches_and_done_reports_it`.
  - `test_fallback_frame_arrives_before_the_other_providers_text`: frames in order `fallback`, `delta`…, `done` with `compute='codex'`, `provider='codex'`, `fallback_from='claude'`.
  - `test_both_unavailable_error_lists_each_provider`: error frame `failures` has claude with `reset_at` and codex with `kind='auth'`.
  - `test_message_during_turn_does_not_switch`: a second `message` with `provider='codex'` while a claude turn runs gets "Wait for the current reply."; stored provider stays `claude`.
  - `test_message_during_approval_does_not_switch`: claude turn waits on an approval; `message` with `provider='codex'` declines it with the text as feedback; no new turn; stored provider stays `claude`.
  - `test_status_change_is_pushed_to_open_sockets`: two sockets; `STATUS.mark_limited('codex', t)`; both receive a `providers` frame with codex `limited`.
  - `test_codex_limit_message_names_codex`.
- [ ] **Step 2: Add** to `test_gateway.py`: `test_post_chat_accepts_provider_and_reports_fallback` and `test_sessions_list_includes_provider`.
- [ ] **Step 3: Run** `uv run python -m pytest -q tests/test_chat_ws.py tests/test_gateway.py`. Expected: new tests fail.
- [ ] **Step 4: Implement.** `Message.provider` is passed to `answer_turn` only when the message starts a turn; the approval-decline branch in `on_frame` ignores it.
- [ ] **Step 5: Run** the full server suite. Expected: PASS.
- [ ] **Step 6: Commit** `feat: provider switch, fallback and status push on the chat wire`.

---

### Task 7: The browser client switch

**Files:**
- Create: `server/bt/client/providers.mjs`
- Modify: `server/bt/client/app.mjs`, `server/bt/client/index.html`, `server/bt/client/style.css`
- Test: `server/tests/providers.test.mjs`

**Interfaces:**
- Consumes: `/providers`, `/sessions` entries' `provider` and `fallback_from`, `ChatResponse.provider`, `.fallback_from`, `.fallback`, the 502 detail's `failures`.
- Produces, in `providers.mjs` (pure functions, tested with `node --test`):
  - `PROVIDER_NAMES = { claude: 'Claude', codex: 'Codex', ollama: 'Ollama', openai: 'OpenAI' }` (moved from `app.mjs`, `codex` added).
  - `optionLabel(status, now)`: `"Codex"`, `"Codex · limited until 4:10 PM"` (via `usageLimitMessage`'s formatter), or `"Codex · signed out"`; `disabled` true when `status !== 'ready'`.
  - `switchLabel(provider, fallbackFrom)`: `"Codex"` or `"Codex (fell back from Claude)"`.
  - `fallbackNotice(fallback)`: `"Claude's usage limit was reached, so Codex answered. Try Claude again at 4:10 PM."` / `"Claude is signed out, so Codex answered."` / `"Claude failed, so Codex answered."`.
  - `bothUnavailable(failures)`: one line per provider, joined with `" "`.
- `index.html`: a `<select id="provider">` beside the send button, hidden when `/providers` lists neither subscription. Its value goes into the `POST /chat` body as `provider`. It is set from the session's `provider` when a session loads, and from `response.provider` after each reply. A fallback adds a status-styled row to the log with `fallbackNotice`. `checkServer` also fetches `/providers` every `READY_POLL_MS` and refreshes the options.

- [ ] **Step 1: Write** `providers.test.mjs` with one test per function above, using fixed `now`, `locale: 'en-US'` and `timeZone: 'UTC'`, as `limit.test.mjs` does.
- [ ] **Step 2: Run** `node --test server/tests/providers.test.mjs`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `providers.mjs`, then wire `app.mjs` and `index.html`.
- [ ] **Step 4: Run** `node --test server/tests/*.test.mjs`. Expected: PASS. Then open the client from `make server` in the browser pane with `FakeProvider`-free dev settings and check the switch renders, greys a signed-out provider, and sends `provider` (read the request body in the network panel).
- [ ] **Step 5: Commit** `feat: provider switch in the browser client`.

---

### Task 8: The Mac composer switch

**Files:**
- Modify: `apple/BTKit/Sources/BTKit/Chat/ChatWire.swift`, `Chat/ChatModel.swift`, `Screens/BT/BTConversation.swift` (`BTComposer`), `Screens/BT/BTLive.swift`
- Test: `apple/BTKit/Tests/BTKitTests/ChatWireTests.swift`, `ChatModelTests.swift`, `BTLiveTests.swift`

**Interfaces:**
- Consumes: Task 6's frames.
- Produces:
  - `ServerFrame.session` gains `provider: String?`, `fallbackFrom: String?`, `providers: [ProviderStatus]`. New cases `.providers([ProviderStatus])` and `.fallback(from: String, to: String, kind: String, resetAt: Double?)`. `.done` gains `provider: String?`, `fallbackFrom: String?`. `.error` gains `failures: [ProviderFailure]` with `public struct ProviderFailure: Decodable, Equatable, Sendable { provider, kind, message: String; resetAt: Double? }`.
  - `ClientFrame.message` gains `provider: String?`, encoded only when set.
  - `ChatModel` gains `provider: String?`, `fallbackFrom: String?`, `providers: [ProviderStatus]`, `notice: String?`. `send()` sends `provider`. `session`, `done` and `providers` frames update them; `fallback` sets `notice` from `BTLive.fallbackNotice`; `func choose(_ key: String)` sets `provider` and clears `fallbackFrom` locally (the server clears it on the next message).
  - `BTLive.providerName` gains `"codex": "Codex"`. New `static func switchLabel(provider: String, fallbackFrom: String?) -> String` and `static func fallbackNotice(from:to:kind:resetAt:now:calendar:) -> String`, same copy as Task 7.
  - `BTComposer`: a `Menu` at the right end of the chip row, shown when `store.btIsLive` and `chat.providers` has both subscriptions. Label: `switchLabel`. Items: each provider with `BTFormat.usageLimit`-style "limited until" text, disabled unless `status == "ready"`. A notice row shows `chat.notice` above the composer until the next send.

- [ ] **Step 1: Write the failing tests:** `ChatWireTests`: decode a `session` frame with `provider` and `providers`, a `providers` frame, a `fallback` frame, an `error` with `failures`; encode `message` with and without `provider`. `ChatModelTests`: a `fallback` then `done` frame leaves `provider == "codex"`, `fallbackFrom == "claude"`, `notice` set; `choose("claude")` then `send()` encodes `"provider":"claude"`. `BTLiveTests`: `switchLabel` and `fallbackNotice` copy, `providerName("codex") == "Codex"`.
- [ ] **Step 2: Run** `swift test --package-path apple/BTKit --scratch-path /tmp/btkit-build --filter "ChatWireTests|ChatModelTests|BTLiveTests"`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full Swift suite. Expected: PASS. Then check the composer in the running app (`make run`): the menu shows, a limited provider is greyed, and the label changes after a fallback. `ImageRenderer` can't check this screen (AGENTS.md).
- [ ] **Step 5: Commit** `feat: provider switch in the Mac composer`.

---

### Task 9: Smoke script and agent notes

**Files:**
- Modify: `server/scripts/smoke_provider.py`, `AGENTS.md`, `docs/PLACEHOLDERS.md` if it lists provider status as sample data

**Interfaces:** none new.

- [ ] **Step 1:** `smoke_provider.py` gains a `switch` mode: one conversation, one real message on Claude, one on Codex with `provider="codex"`, then one on Claude, printing each turn's provider, preamble byte count and elapsed time (no text). Not run in CI.
- [ ] **Step 2:** `AGENTS.md` module table: `handoff.py` now covers markers and `bt_conversation_read`. Learned-mistakes entries: "`answer_turn` stores the reply and moves the provider's marker; callers must not add the `bt` turn again." and "`BT_PROVIDER` is only the default for new conversations; the stored `sessions.provider` wins."
- [ ] **Step 3: Run** the full server, browser and Swift suites. Expected: PASS.
- [ ] **Step 4: Commit** `docs: provider switching notes and smoke mode`.

## Not in this plan

- Storing tool calls and outputs in the transcript (the 2,000-character tail cut then applies to them).
- T3 Code features BT has no use for yet: a budget sized to each model's context window, per-native-thread delivery tracking, and auto-resume after a usage limit resets.
- A status pre-check before each turn.
- Codex or Claude sign-in UI in the browser client.
- Numbered events for reconnect replay and the 20-second heartbeat.
- Voice: it stays on Ollama and ignores the switch.
