# Mac 11 developer handoff

This is for whoever builds the Mac 11 screens in SwiftUI. [navigation.md](navigation.md) describes what each screen does and why. This file covers how to build it: the scene structure, each screen's views and states, the data each one needs, and what the mockups leave open. Visual values and component specs are in [system/tokens.md](system/tokens.md); where a mockup and the tokens disagree, use the tokens.

The product requirements live in `docs/superpowers/specs/2026-12-20-mac-11-design.md`. Nothing here changes them.

## App structure

| Scene | SwiftUI | Notes |
| --- | --- | --- |
| Main window | `WindowGroup` with a unified title bar | Traffic lights, the BT mark, six pill tabs (Home, Inbox, Chat, Calendar, Focus, Projects) and a status cluster on the right: stale-source warning, date and weather, Firefly state, live focus pill. ⌘1 to ⌘6 switch tabs. |
| Settings window | `Settings { }` | Opens from BT › Settings… and ⌘,. |
| Menu bar extra | `MenuBarExtra(...).menuBarExtraStyle(.window)` | Stable icon. Shows the single most important item, three permanent rows and a footer. |
| Notifications | `UserNotifications` | Standard banners. Categories with actions only for yes/no decisions. |

There are no floating panels. The Inbox reply window is a sheet inside the main window.

Minimum window size is 1000 × 680 (navigation.md describes how the status cluster collapses below 1200pt).

Keyboard: ⌘N new chat, ⇧⌘N temporary chat, ⌘F search the current screen, ⌃⌘S toggle the side list, ⌘T today in Calendar, Escape closes the top sheet or popover or goes back one level.

## Screens

Each entry lists the views to build, the states to support and the mockup states you can open by URL.

### Home

- **Layout:** full width. A lead number with its meaning, then sections that change with the time of day: morning 5 AM to noon, afternoon noon to 5 PM, evening 5 PM to 5 AM. The owner sets these hours in Settings › Home schedule.
- **Data:** the briefing (made on Firefly at the configured hour), today's events, commitments and free intervals, active projects with time spent and next milestones, tomorrow's deadlines.
- **States:** morning with the briefing unread and read, afternoon, evening, a stale source (an unavailable calendar must never look like a free day).
- **Type and color (owner, 2026-12-24):** Home follows its mockups exactly, including type sizes and colors that differ from the tokens. They're in `HomeStyle.swift`.
- **Mockups:** `home/home-morning.html`, `home/home.html` (sections `#chat`, `#changes`, `#job`), `home/home-evening.html`.

### Inbox

**Replaced on 2027-01-01** by layout 1 of `inbox/proactive.html`. Build from its [design](../../docs/superpowers/specs/2027-01-01-proactive-inbox-design.md), which drops the filters, threads and reply window below.

- **Layout:** one conversation with BT, full width, in a centered column of about 700pt. Filter chips and search sit above it and a composer below.
- **Views:**
  - BT bubble and owner bubble
  - Time label, shown only after a 30-minute gap
  - Decision card inside BT's bubble: changes, approval, or grouped review
  - Result bubble, with Undo or "Retry the failed one"
  - Briefing summary card
  - Reply window
- **Reply window:** a sheet over a 60% scrim. If the conversation has a document (briefing, email draft, research notes), the document sits on the left and the chat, about 440pt, on the right. Otherwise the chat fills an 860pt window. Escape, the close button or a click outside closes it.
- **Behavior:**
  - A decision posts the owner's choice as their bubble ("Accept 1 of 2"), then BT's result.
  - A stale pitch shows a held result, then BT's revised pitch with a new card. Only the newest card is live.
  - A new topic typed in the composer becomes its own conversation and also appears in Chat.
  - The first reply to a message adds that thread to Chat.
- **States:** an open pitch, a partial accept, decline, an approval waiting, allowed and denied, a partial failure with retry, a stale pitch, a briefing, an empty filter, BT typing.
- **Mockup params:** `?t=<id>` opens a reply window (`gym`, `thu`, `n2` has a document); `?b=morning` opens the briefing; `?f=pitch|approval|brief|resolved` sets the filter; `?act=allow:codex` replays a decision.

### Chat

- **Layout:** a side list grouped by project, with a detail thread. The composer has a tray tucked under it: model chip, reasoning effort chip and context meter. The same composer is used in Inbox replies.
- **States:** a normal chat, a temporary chat (isolated, nothing remembered), a chat that started in Inbox, a chat with an inline calendar view.
- **Mockup:** `nav/shell.html#chat`; `?models` opens the model picker and `?effort` opens the effort menu.

### Calendar

- **Layout:** Day, Week and Month views, with an inspector on the right that the owner can close. BT's proposed blocks are drawn as suggestions (dashed and hatched) until accepted.
- **Behavior:** calendar changes always need approval. University events can be edited. Find events again by identifier plus occurrence date after every save (see the EventKit note in `AGENTS.md`).
- **States:** proposals pending, an all-day event, an event popover, custom repeat, a canceled class, a missing source.
- **Mockup params:** `?v=day|week|month`, `?ev=<index>`, `?closed`, `?ad`, `?custom`, `?applied` (Thursday after the canceled-class pitch is accepted).

### Focus

- **Layout:** the timer leads. A checklist comes from the project's next steps, and a hard stop reads the next event.
- **States:** idle, prepared, running, break, summary, running late against the hard stop, full screen.
- **Behavior:** +5 min extends a session. Routine notifications wait for the break, then arrive as one summary. A banner never starts focus.
- **Mockup params:** `?s=idle|prepared|running|break|summary`, `?late`, `?fs`.

### Projects

- **List:** a status sidebar (All open; Building, Exploring, Sparks, Paused; Shipped, Killed) and projects grouped Today, This week and Earlier. Each row shows the status mark, the name and purpose, the next milestone with a segmented progress bar over the next step, and last worked, which turns into New chat and Start focus buttons on hover or keyboard focus. New project (⌥⌘N) opens a popover that creates a spark.
- **Detail:** Overview, Roadmap and Settings tabs. The Overview has Last 7 days, Next milestone, 26 weeks of activity squares with a split bar, Conversations, and a right sidebar with About, Next up and Timeline. A status tag appears next to the name when the project isn't Building.
- **Mockup params:** `?p=bt|chem|portfolio|...`, `?tab=overview|roadmap|settings`, `?f=<status>`, `?np`, `?more`, `?convall`, `?hover=<id>`, `?tip=<n>|split`.

### Settings window

- **Layout:** a sidebar with search and icon rows, and grouped forms on the right. An amber dot marks a section that needs attention.
- **Sections:** General, Home schedule, Providers, Integrations, Permissions, Notifications, Automations, Memory, Skills, Backup and updates. Developer appears in BT Dev builds only.
- **Home schedule (owner, 2026-12-25):** a 24-hour clock with noon at the top and one hand each for Morning, Afternoon and Evening. Drag a hand, or click it and use the arrow keys. Mockup and measurements: [home-schedule-clock.html](settings/home-schedule-clock.html).
- **Providers (owner, 2026-12-24):** each subscription has its logo, plan, CLI version and status, then a card per usage limit, after [usage_design.png](../../docs/usage_design.png) in Mac 11's colors. The marker on the bar is how much of the window has passed. Amber means over 60% used. This replaces the mockup's Subscriptions group.
- **Integrations:** one row per service with Read, Change and Watch switches. A dash marks an action that isn't available, such as Gmail sending.
- **Rules that can't be turned off:** calendar approval, isolated temporary chats, and skills and automations never adding permissions. Each shows a lock and "Required".
- **Mockup params:** `?s=general|home|providers|integrations|permissions|notifications|automations|memory|skills|backup|developer`.

### Menu bar extra

- **Layout:** the single most important item (an imminent meeting, a pitch, a focus timer), then three permanent rows in a fixed order: Inbox count, next event, next thing due. The footer has Open BT (⌘O), Settings… (⌘,) and Quit BT (⌘Q).
- **Behavior:** the Mac ranks candidates locally. Never start a model turn just to rank or deliver an alert.
- **Mockup:** `menubar/menubar.html#focus|meeting|pitch`; `?empty` shows the nothing-to-report state, where the top reads "All clear" and names the next event.

### Notifications

- **Categories:**

  | Type | Buttons | Clicking opens |
  | --- | --- | --- |
  | Approval | Allow once, Deny (Time Sensitive) | Inbox, on the approval |
  | Deadline within 24 hours | Remind me in 1 hour (Time Sensitive) | Calendar Day, on the deadline |
  | Source problem | Reconnect… | Settings › Integrations |
  | Pitch | None (badge only by default) | Inbox, on the pitch |
  | Priority change | None (Time Sensitive, comes through quiet hours) | Calendar Day, on the event |
  | After focus | None | Inbox, at the first item |

- **Threads:** Approvals and deadlines, Inbox, Briefings. Briefings are delivered quietly.
- **Mockup:** `notifications/notifications.html?k=<type>`, `&hover` shows the buttons, `?nc` shows Notification Center.

## Accessibility and resizing

- Text follows the system size setting through `Font.custom(_:size:relativeTo:)`.
- Contrast: body text is at least 4.5:1 everywhere. Use act-fill for primary buttons and muted-b for gray text inside bubbles, as [system/tokens.md](system/tokens.md) explains.
- Reduce Motion turns off the panel and control animations and the typing dots.
- Every icon-only button has an accessibility label. Hover-only controls (the Inbox Reply arrow, the Projects quick actions) also appear on keyboard focus.
- The mockups are drawn at 1440×900, and the Inbox was checked down to 1000pt wide. Grouped lists and the Inbox column have fixed maximum widths and center in wider windows.

## What the mockups don't settle

- **Sample data:** everything is sample data. `docs/PLACEHOLDERS.md` tracks what still runs on samples in the current app.
- **State between screens:** a decision in one mockup doesn't carry to another. For example, unticking a change in Inbox doesn't change Calendar.
- **Main Inbox composer:** BT has to decide whether a message continues the topic it just asked about or starts a new one. The design's suggestion is to treat a message sent within a few minutes of BT's question as the answer to it.
- **Gmail actions:** sending, archiving and labeling stay unavailable until the owner picks specific actions and approval rules (spec, Operating boundaries).
- **Shift for the traffic lights:** Home's top bar needs to move right to make room for the traffic lights in the native window.
