# Settings and memory

Settings has eight sections: General, Home schedule, Providers, Integrations, Permissions, Memory, Skills and Developer. Memory lists the facts BT saved, and the owner can edit or delete them there.

## Sub-features

- `settings-open`: opening the window and moving between sections.
- `settings-search`: finding a section.
- `settings-providers`: who is signed in, on this Mac and on the server.
- `settings-memory`: reading, editing and deleting a memory.

## How to get to it (user POV)

- Press ⌘, or choose Settings… in the app menu.
- Click the provider summary under Chat's side list, or the hub status in the title bar.

## Driving it with bt-verify

Preconditions: for memory, allow the seeded pitch in [Inbox](inbox.md) first.

- **Open.** `$B ui menu "BT Verify" "Settings…"`, then `$B ui wait "Search settings"`.
- **Visit each section.** `$B ui press Providers`, and so on. A section with a problem has a longer name, such as "Providers, needs attention", which the short name still finds.
- **Search.** `$B ui set "Search settings" codex`. The list keeps the sections that match.
- **See the memory.** Clear the search, then `$B ui press Memory`. "Prefers window seats" is listed.
- **Change it.** `$B ui press "Edit or delete Prefers window seats"` opens its menu. `$B ui press "View or edit" --role MenuItem` opens the form: set "What BT remembers" and press Save. "Delete…" is in the same menu. Read the file in the `memory` folder afterwards.
- **Go back.** `$B ui menu Window BT`.
- **Proof.** `$B ui shot PATH --window "BT Verify Settings"` for each section you changed. Compare with `design/mac-11/settings/settings.html`, and `home-schedule-clock.html` for the clock.

## Gotchas

- Server address shows this run's port. It comes from the launch command, so a new address typed there has no effect.
- "Launch BT at login" is off in a copy. Don't turn it on: the login item would point at a folder that `down` deletes.
- Integrations always needs attention here, because Calendar isn't connected.
