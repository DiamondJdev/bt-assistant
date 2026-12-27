# Projects

Projects lists what the owner codes on, with time this week, a weekly goal and a roadmap. It still uses the older Sand Grid design.

## Sub-features

- `projects-empty`: what a new owner sees.
- `projects-activity`: coding time arriving from the editor.

## How to get to it (user POV)

- Click the Projects tab or press ⌘6.
- Click Open Projects on Home.

## Driving it with bt-verify

Preconditions: a new run.

- **Empty.** `$B ui press Projects`. It reads "No projects yet".
- **Add activity.** `$B seed coding my-project`. Without a reload, the screen lists my-project with "1h 00m this week" and "Coding now".
- **Keep it.** `$B restart app`, then open Projects. The hour is still there and hasn't doubled.
- **Proof.** Take `$B ui shot` of both states. The Mac 11 mockup, `design/mac-11/projects/projects.html`, isn't built yet, so compare with the current screen on `main`.

## Gotchas

- Seeding again adds another hour of heartbeats over the same minutes, so the total stays about an hour.
- BT deletes each heartbeat file once it has read it. An empty `inbox` folder means it worked.
