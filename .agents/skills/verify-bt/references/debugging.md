# Debug and profile BT

Start a run with `bt-verify up` first. `$B` is `.agents/skills/verify-bt/scripts/bt-verify`, and `P=$($B info pid)`.

## Which tool

| Question | Tool |
| --- | --- |
| What happened, in what order? | `$B logs --last 10m`, or `make logs CATEGORY=chat` to follow every BT on this Mac |
| How long did a turn take, and where? | Developer › Diagnostics… |
| What did the server store? | `sqlite3 -readonly "$($B info db)"` |
| Why is it slow, or using CPU? | `$B trace "Time Profiler"` |
| Which views redraw too often? | `$B trace SwiftUI` |
| Why does scrolling stutter? | `$B trace "Animation Hitches"`, with BT in front |
| Why is launch slow? | `$B trace "App Launch" --launch` |
| It's stuck now. Where? | `sample $P 3 -file "$($B info evidence)/sample.txt"` |
| Does memory grow? | `footprint $P`, `heap $P`, `leaks $P` |
| What is this value? | `lldb` |

## Diagnostics

```sh
$B ui menu Developer "Diagnostics…"
$B ui press "Instruments signposts"     # adds BT's own timings to traces
$B ui press "Test runtime"
$B ui tree --window "BT Diagnostics"
$B ui menu Window BT                    # back to the main window
```

It shows each turn's total time, time to first text, and p95 for decoding, Markdown and scrolling. Turning signposts on lasts until the app quits.

## Traces

`trace` records, saves the `.trace` with the evidence and prints a summary. It attaches to the running app, so drive the app while it records:

```sh
$B trace "Time Profiler" --seconds 10 > "$($B info evidence)/trace.txt" &
sleep 3                                 # xctrace takes a moment to attach
$B ui set "Message BT" "Write a 150 word note with a table."
$B ui press Send --role Button
wait
```

`xctrace list templates` lists the others, such as Allocations, Leaks, Network and Swift Concurrency. The summary covers CPU, hangs, hitches, SwiftUI updates and BT's signposts. For anything else, export a table or give the owner the file to open in Instruments:

```sh
xctrace export --input FILE.trace --toc
xctrace export --input FILE.trace --xpath '/trace-toc/run/data/table[@schema="os-log"]'
```

`scripts/trace-report FILE.trace` summarizes an existing trace again.

- Use `--mode profile` for numbers. Debug builds spend time in unoptimized Swift that the owner never sees.
- Compare the same steps before and after, at least three times each. One run is an anecdote.
- Record 5 to 10 seconds. A few seconds of SwiftUI or Animation Hitches is already over 100 MB.
- `--launch` restarts the app, so turn signposts on again after it.
- macOS draws less for a window nobody can see. Run `$B ui front` before you measure hitches.

## Debugger

`lldb` pauses the app while attached. Use batch mode, and always detach:

```sh
lldb -p $P --batch -o "thread backtrace all" -o detach
lldb -p $P --batch -o "breakpoint set -f ChatModel.swift -l 289" -o continue -o "frame variable" -o detach
```

The second waits until something hits the breakpoint, so run it in the background and then drive the app. An error in one command ends the batch, so check variable names first. Use a debug build, because profile builds optimize variables away.

## Leaks

`leaks` finds a few hundred small leaks after normal use, mostly from Apple's frameworks. Look for BT's own types and for growth: repeat an action 20 times and compare `footprint $P` before and after.

## Tests

`make test FILTER=…` and `make test SUITE=server FILTER=…` are faster than the app for logic. `docs/PROVIDER-CHECKS.md` covers the provider smoke scripts.
