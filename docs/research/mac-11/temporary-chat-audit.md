# Temporary chat: what each provider leaves on the Mac

December 24, 2026 · Claude Code 2.1.352 and 2.1.358 pass · Codex 0.175.0 is not cleared · [R5](r5-capabilities.md)

BT allows temporary chat with Claude Code 2.1.352 and 2.1.358 only. Codex stays unavailable until a signed-in audit passes.

## Setup

- Mac on Darwin 27.0.0. BT resolves `claude` to `/opt/homebrew/bin/claude` 2.1.352 and `codex` to 0.175.0.
- Claude used the owner's existing Keychain sign-in, without copying it. Nine short turns ran on Haiku with made-up text.
- Codex ran signed out against a local fake model, so it made no real turns.
- Every run had a random marker and a throwaway folder. A run that saves its session was the control for each provider.

The search looked for the marker as UTF-8, UTF-16 and base64 in the throwaway folder. It also read every file that changed during the run in `~/.claude`, `~/.claude.json`, `~/.codex`, `~/.cache`, `~/.local/state`, `~/.local/share/claude`, `~/Library/Logs`, Claude's folder in `~/Library/Caches`, `/private/tmp/claude-<uid>`, and the BT and BT Dev state folders. Those last two hold BT's database, recovery records and logs. The audit printed file names and counts only.

## Claude Code 2.1.352

Each turn starts its own CLI with these settings, in a folder that is removed when the turn ends:

| Setting | Effect | Documented |
| --- | --- | --- |
| `--no-session-persistence` | No saved session | [Yes](https://code.claude.com/docs/en/cli-reference) |
| `CLAUDE_CODE_SKIP_PROMPT_HISTORY=1` | No prompt history or transcript | [Yes](https://code.claude.com/docs/en/env-vars) |
| `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_TMPDIR`, `TMPDIR` | Config and scratch files go in the turn's folder | [First two](https://code.claude.com/docs/en/env-vars) |
| `CLAUDE_SECURESTORAGE_CONFIG_DIR=""` | Uses the normal Keychain sign-in with a different config folder | No |

The last one is needed because Claude Code [ties its Keychain entry to the config folder](https://code.claude.com/docs/en/authentication). Without it, 2.1.352 reports signed out. If a later version drops it, temporary chat should fail as signed out.

| Run through BT's companion | Result |
| --- | --- |
| Control, saving on | The marker was in a saved session file |
| Two turns, normal close | The second turn remembered the first. While it ran, the folder held `.claude.json`, its backup, a plugin list and two process files. Nothing was left after each turn |
| Stop during a reply | Nothing left |
| Companion killed during a reply | No process survived. Three files were left for the app to remove, none with the marker |
| App gone during a reply | No process survived and nothing was left |

No changed file outside the throwaway folder held a marker: 0 of 5 in the two-turn run and 0 of 19 in the others. No session or project entry for the runs appeared in `~/.claude/projects`. A separate run in which macOS denied writes outside the turn's folder also completed.

After a crash of the companion, the app removes the folder at once. If both crash, the app removes it at its next launch. Unit tests cover both removals with fake files.

## Claude Code 2.1.358

The same script gave the same results, with one difference. No changed file outside the throwaway folder held a marker (0 of 9), and nothing was left after a normal close, a stop or the app going away.

When only the companion is killed, the CLI now finishes its reply before it exits. In three runs that took 8.7 to 9.8 seconds, and left three to five files without the marker. The app doesn't wait for it: `CompanionProcess` kills the whole process group when the companion exits, then removes the folder.

## Codex 0.175.0

| Signed-out run with a fake model | Result |
| --- | --- |
| Regular thread | The marker was in the rollout file and the write-ahead logs of two databases |
| `thread/start` with `ephemeral: true` | No marker and no thread ID |
| The same, killed during the turn | No marker. The thread ID remained in the name of a shell snapshot |

This is promising but doesn't cover the signed-in ChatGPT connection. BT's Codex sign-in exists only in BT Dev's own state folder. Testing with it would mean copying the credentials or writing to the owner's state, so the audit stopped there. To finish it, sign Codex in to a throwaway `CODEX_HOME`, then repeat these runs with real turns.

## What the provider keeps

These are the providers' published policies. The audit can't check them.

- Anthropic keeps consumer Claude Code data for five years if the account allows it to be used for model improvement, and 30 days if not. [Data usage](https://code.claude.com/docs/en/data-usage)
- OpenAI says ChatGPT's training controls apply to Codex. The page gives no retention period. [Codex with a ChatGPT plan](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan) Its 30-day limit for ChatGPT's own Temporary Chat doesn't mention Codex. [Temporary Chat FAQ](https://help.openai.com/en/articles/8914046-temporary-chat-faq)

## Limits

- The search didn't cover `~/Documents` or the synced vault, compressed data, swap or the Keychain.
- No backup was made and restored. BT's backups copy its database, which temporary turns never reach. The turn folder is under `TMPDIR`, which Time Machine leaves out.
- The audit drove the real companion from a script. The running BT Dev app wasn't tested.
- Attachments aren't offered in temporary chat, so none were tested.

## Allowing a new Claude version

Every Claude Code update turns temporary chat off until its version passes. From `server/`, run:

```sh
uv run python ../scripts/audit_temporary_chat.py
```

It spends about six short turns. If the control finds its marker and every other count is zero (after a killed companion, files without the marker may remain, and the CLI may take up to 10 seconds to exit), add the version to `TESTED` in `server/bt/companion/temporary.py`.
