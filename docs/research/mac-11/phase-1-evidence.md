# Mac 11 Phase 1 installed evidence

December 22, 2026 · Installed at `ec6c597`, retested through `abd61d0` · Phase 1 stays open until the pending checks below have results · [Plan](../../superpowers/plans/2026-12-21-mac-11-phase-1.md#task-9-prove-the-installed-runtime-on-both-hosts) · [Inventory](phase-1-inventory.md)

BT Dev ran from `/Applications` against a disposable hub on `127.0.0.1:8081` with its own database. The Mac runs macOS 27.0.1 (26A434) with Xcode 27.2, Claude Code 2.1.352 and Codex 0.175.0. The plan's baseline was Claude Code 2.1.330. The Firefly checks used a throwaway pod in its own `bt-trial` namespace, with its own volume, token and provider homes. The live BT pod kept running with no restarts, and the production Mac app was never opened.

`make build` signs ad hoc, so these builds passed an Apple Development identity to `xcodebuild` directly.

## Defects found and fixed

| Defect | Evidence | Fix |
| --- | --- | --- |
| Chat crashed when an accessibility client read a message. | After a relaunch that recovered a turn, or while a reply streamed, repeated reads overflowed the stack in SwiftUI's label lookup. It happened in 2 of 2 relaunch runs, and a third report followed the streaming run. The cause was an accessibility label on selectable text. | `89c5bf5` names the message group instead. The same script then finished all four runs without a crash. A unit test can't reach this, because a test process exposes no windows to accessibility clients. |
| A fresh install couldn't turn on launch at login. | macOS reports `.notFound` for an app that has never been registered. BT treated that as unavailable and never registered. The production Settings toggle had the same fault. | `abd61d0`, with `aFreshInstallCanEnableLogin`. The installed app then registered, and macOS listed it as enabled and allowed. |

## Automated checks

At `abd61d0`: 519 Swift, 548 server, 21 Node and 51 script tests passed, and the Release build succeeded. At `ec6c597` the loopback fixture recovered the same receipt after a client restart, with one provider start, one authorized read, one user row and one reply.

## Installed app

| Check | Result |
| --- | --- |
| Signature | Pass. Strict verification passed, and all 76 nested binaries carry the app's Team ID. Gatekeeper rejects the app because it isn't notarized (R12). |
| Relocation | Pass. A copy under a path with spaces verified, and its bundled runtime passed the 15 companion process tests. |
| Signed upgrade | Pass. Installing over the app twice left the Dev store and profile ID byte-identical. Both builds were version 0.1.0. |
| Startup | The window appeared about a second after opening. The companion didn't start until Chat needed it. |
| Size and memory | 138 MB on disk. During a Claude turn, resident memory peaked at 421 MB: app 141, Python 66, Codex 55, Claude 159. |
| Orphans | Pass. After a force quit mid-turn the companion was gone within a second. A normal quit left no processes. |
| Logs | Pass. A search of 30 minutes of app logs and the hub log for words from the test messages found nothing. No Keychain errors appeared. |

## Chat turns with Claude

These used the owner's Claude Pro sign-in and Haiku 5.5.

| Check | Result |
| --- | --- |
| Turn with a local tool | Pass. BT read the focus timer correctly and saved one user row and one reply in about 3 seconds. The pending file was cleared. |
| Stop | Pass. The turn ended as interrupted with no reply. |
| Server killed mid-turn | Pass. The reply finished on the Mac and Chat said it was waiting. It was saved once after the server returned. |
| App killed mid-turn | Pass. The turn was cancelled on relaunch, and the model didn't run again. |
| Cold start with the server down | Pass. Chat said the list might be out of date, then reconnected by itself. |
| Send from Home, then switch tabs | Pass. One user row and one reply. |
| Draft kept while Settings was open | Pass |

## Local calendar and usage limits

| Check | Result |
| --- | --- |
| Authorized read | Pass. Claude called the calendar tool and returned a count. |
| Write | Pass. Asked to add an event, Claude said access was read-only. A later calendar read found no such event. |
| Revoked access | Pass after a relaunch. BT said Calendar access was off, both in Chat and on Home. After `tccutil reset`, the app already running could still read until it quit. BT asks macOS before each read, and macOS kept giving that process the old answer. Turning access off in System Settings was not tried. |
| Codex usage limit | Pass, live. The first Codex turn hit the plan's limit. BT showed the reset time, kept the message, made no Claude call by itself and offered **Ask Claude instead**. Clicking that ran one Claude turn. |

## Mac and Firefly

The Mac ran each turn with Claude, and the pod stored it. The pod reported both providers signed out while the Mac was signed in, so the two hosts hold separate sign-ins.

| Check | Result |
| --- | --- |
| Turn saved on the Pi | Pass. One user row and one reply under the Mac's profile ID. |
| Connection cut mid-turn | Pass. The reply waited on the Mac and was saved once after reconnecting. |
| Pod deleted mid-turn | Pass. The new pod kept the reservation on its volume and saved one reply. |
| Pod memory | 128 MiB with no provider running. |

## Design checks

| Check | Result |
| --- | --- |
| 1440×900 | Pass. Traffic lights clear the tabs. |
| 1200pt wide | Discrepancy. The "Focus paused" pill wraps to two lines. |
| 1199pt wide | Pass. Status condenses to icons, and the focus time stays. |
| 1000×680 | Pass. This is the enforced minimum. Focus and Projects still use the old screens and need scrolling. |
| Morning, afternoon and evening Home | Pass for structure, using `-BTNow`. Calendar was not connected, and Home said so without calling the day free. |
| VoiceOver | Pass. The main window and the Settings pages opened have names in the accessibility API. The owner reported doing the VoiceOver and menu bar panel checks and raised no problems. |
| Keyboard | Pass. ⌘1, ⌘2, ⌘3, ⌘5, ⌘N and ⌘, were typed and opened the right place. With the model picker open, ⌘3 and ⌘5 chose models instead. Commands for later phases are disabled and say so. |
| Reduce Motion | Checked in code only. Every Mac 11 animation turns off with the setting. |
| Dock and repeated opening | Pass. One window each time. |
| Launch at login | Pass with a simulated login event: no window, no companion and no network connection. Opening the app then showed one window. |

Two wording problems remain. Settings tells a signed-out Codex user to sign in from Settings while they are already there. Claude also answered one text request in a single sentence "since this output is read aloud", so a voice instruction reaches text chat.

## Pending

- A completed Codex turn, its calendar read and sign-out. The usage limit resets at 5:43 PM. Claude can't be signed out separately, because BT Dev shares the owner's Claude Code sign-in.
- A real logout, login and restart, and revoking the login item in System Settings.
- A notification click, and larger text.
- BT Dev beside an installed production BT. None was found on this Mac, and macOS blocked a backup of its old data, so a release build was not opened.
- One test dispatch per provider in the trial pod, which needs both sign-ins.
- Claude account eligibility and extra-usage settings.

## Exit decision

| Required result | Status |
| --- | --- |
| BT Dev coexists with production and starts silently | Open. Silent start and upgrade passed. Real login, revocation and coexistence are pending. |
| Approved shell and direct Chat work in the installed app | Open. Passed with Claude after the crash fix. The owner reported the VoiceOver and menu bar panel checks done. A notification click and larger text are pending. |
| A regular turn runs locally with independent subscription profiles | Open. Claude passed on the Mac. A completed Codex turn and both Firefly providers are pending. |
| Local tool execution respects the current grant | Open. An authorized read, a refused write and a revoked grant passed with Claude. Codex is pending. |
| One canonical reply survives a disconnect | Met, in the fixture and live against both a local hub and the Pi pod. |
| Release and backup risks are visible | Met. See the [inventory](phase-1-inventory.md). |
