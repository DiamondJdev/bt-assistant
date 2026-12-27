# Home

Home greets the owner, suggests the next step and shows focus time, the latest conversation and what waits in Inbox. It changes in the morning, afternoon and evening.

## Sub-features

- `home-greeting`: the greeting and its sentence for the time of day.
- `home-step`: the suggested step and its button.
- `home-boxes`: Focused, Latest conversation and Waiting in Inbox, each of which opens its screen.
- `home-ask`: sending a message from Home.

## How to get to it (user POV)

- Open BT. It starts on Home.
- Click the Home tab, choose Go › Home or press ⌘1.

## Driving it with bt-verify

Preconditions: a new run.

- **See each time of day.** Run `$B down`, then `$B up --now 2026-12-22T09:00:00-06:00`. The heading starts "Good morning". Repeat with `14:00` and `20:00`.
- **Get a suggestion.** Run `$B seed pitch "Prefers window seats"`. "An agent asks to run memory_write" appears with a Review button, and the last box reads "Waiting in Inbox, 1".
- **Follow it.** Run `$B ui press "Review An agent"`. Inbox opens on that request.
- **Open a box.** Run `$B ui menu Go Home`, then `$B ui press "Focused"`. The Focus tab is selected.
- **Ask from Home.** On Home, run `$B ui set "Message BT" "Reply with one word: hi"` and `$B ui press Send --role Button`. Chat opens with the new conversation.
- **Proof.** Take `$B ui shot` at 1440 × 900 and after `$B ui resize 1000 700`. Compare with `design/mac-11/home/`: `home-morning.html`, `home.html` and `home-evening.html`.

## Gotchas

- `--now` moves only what screens show. The focus timer and message times keep real time.
- Without Calendar access the countdown and timeline show dashes. That state is correct, and the mockups show the connected one.
