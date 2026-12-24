# BT Mac 11 · Navigation and structure

Stage 2 draft, 2026-12-21. Prototype: [nav/shell.html](nav/shell.html). Decisions marked **owner** were chosen by the owner; the rest are design calls open to review.

## Window

One main window, a Settings window, the menu bar extra and notifications. No floating panels.

The top bar is a unified title bar: traffic lights at the far left, the BT mark, six pill tabs, then the status cluster on the right (stale-source warning, date and weather, Firefly state, live focus pill). Tabs: Home, Inbox, Chat, Calendar, Focus, Projects (**owner**).

Minimum window 1000 × 680. Below 1200 pt wide, the status cluster collapses to icons with tooltips and the focus pill keeps its time. Tabs never collapse.

## Destinations

| Tab | Layout | Inside the tab |
| --- | --- | --- |
| Home | Full width | Morning, afternoon or evening variant by configured time. No sub-navigation. |
| Inbox (approved 2026-12-21; mockup `inbox/inbox.html`) | One conversation, full width, replies in a centered window (**owner**) | Inbox reads as a single text conversation with BT: BT in gray bubbles on the left, the owner in light bubbles on the right, a centered time label only after a 30-minute gap. Filter chips (All, Pitches, Approvals, Briefings, Resolved) and search sit above it; a "Message BT" box sits at the bottom, and each new topic becomes its own conversation that also appears in Chat. Pitches, approvals and reviews carry their card inside BT's bubble (checkbox rows for partial approval; Decline, Ask questions, Accept N). A decision posts as the owner's bubble ("Accept 1 of 2") and BT answers with the outcome, plus Undo or "Retry the failed one" where they apply. A stale pitch is a held reply ("Held: your calendar changed") followed by BT's revised pitch. Briefings are a BT message with a summary card and Read briefing. Hovering a BT bubble shows a Reply arrow; replying, "N replies" or Read briefing opens a centered window over the Inbox: title, status (Waiting on you, Done, Read at …), Open in Chat and close. If the conversation has a document (briefing, email draft, research notes) it shows on the left and the chat (about 440pt) on the right; otherwise the chat fills a narrower window. Escape, close or clicking outside closes it. |
| Chat (approved 2026-12-21; mockup `nav/shell.html#chat`) | Side list + detail (**owner**) | List grouped by project folders, folders grouped by status, then Unassigned. New chat and temporary chat at the top of the list. Each project folder row has two buttons at its right edge: plus starts a new chat in that project, and a slider opens the project sheet (**owner**). New project is a folder-plus icon in the list header, beside New chat and Temporary chat. Detail is the conversation; agent activity stays inline and collapsible. |
| Calendar (approved 2026-12-21; mockup `calendar/calendar.html`) | Full width | Toolbar: Today, previous and next, title, Week/Day/Month, sidebar toggle. Opens to Week. Day is one wide column for the chosen date (no header row; the title names the day), each event on one line with time, place and calendar. Month is a Monday-first grid with up to three lines per day (deadlines first, then events by time; proposals keep the dashed outline) and "N more"; clicking a date or "N more" opens that day, clicking an event opens its popover. All-day events (deadlines, holidays, exams) sit in the row above the grid in Week and Day and at the top of each Month cell, and open the same popover. Previous and next step by a day, week or month; ⌘T returns to today. The right sidebar holds BT's proposals card (approve or remove each block, Approve all), then event details or a day summary, then an "Ask BT about this week" button at the bottom. With the sidebar closed, clicking an event opens a popover beside it with the same editable fields (title, date, an All-day switch that hides the times, start and end time, repeat, alert, location, calendar, notes; the repeat menu ends in Custom…, which opens a small panel: frequency, every N days/weeks/months, and day toggles for weekly, so "every other week on Mon and Wed" works); edits save as you make them, Escape or a click outside closes it. Every calendar, University included, is editable here. A proposal's popover has Remove and Approve. Proposals show in the grid as hatched, dashed blocks you can drag and resize. |
| Focus (approved 2026-12-21; mockup `focus/focus.html`) | Today column + stage + checklist column | Timer first (**owner**): it has to read from arm's length on a second display. A 300pt left column shows the hard stop (next calendar event: time, title, place, time until, and whether this session ends before it, amber with an end-by time when it doesn't) and focused today (total and an 18-segment bar toward the daily goal). The stage holds a large time-left numeral inside a ring of 150 thin twisted strokes on a slowly turning, slightly uneven loop; lit strokes are the time left, so the ring drains with the number (motion stops under Reduce Motion). Below: interval pips, the current task in large type, and Pause, +5 min, End session (+5 min also extends a break), interval pips, the current task in large type, and Pause / End session. The 340pt checklist column on the right can be hidden; BT's suggested tasks are dashed with Add and ✕. Full screen (⌃⌘F) hides the top bar and fades the checklist until hovered. States: idle (project, work/break/interval steppers, end time, Start), prepared (the dial at full time with Edit and Start), running, break (muted dial, next task, what was held during focus with Review), summary (time focused, tasks done, day total, then Done, Another round, Ask BT to schedule the rest). |
| Projects (approved 2026-12-21; mockup `projects/projects.html`) | Full width, push to detail | List: a status source list on the left (All open; Status: Building, Exploring, Sparks, Paused; Closed: Shipped, Killed; each with a count) and the projects on the right, grouped Today / This week / Earlier by when you last worked on them. Each recency group is one inset grouped list (single border, hairlines between rows, 8pt spacing grid, group gap 16pt). A row has four columns: status mark; name (17pt bold) over a one-line description of what the project is for; the next milestone (name, "4 of 9", segmented progress bar) over a quiet muted "Next" step with any deadline as an outlined chip; and last worked, which swaps to two quick-action icon buttons (New chat, Start focus) on hover or keyboard focus. Sparks without a milestone or step show "No milestone yet" and "Next None · Add one". The sidebar and the first group heading share a top edge. Search filters as you type (⌘F). Top right: a More menu (sort by Last worked or Name, Import from a folder…, Edit project templates…) and New project (⌥⌘N), a popover with the idea, a type picker and Create; new projects start as sparks and a toast offers Open and Undo. BT's automatic status changes are not shown on the list. Detail pushes in place ("Projects › Name", Escape goes back) with New chat and Start focus and no subtitle line; projects that aren't Building show a small status tag after the name, e.g. Paused or Spark (status, type and description live in Settings and About; Shipped and Killed are marked "Your call" in the Settings status menu), then tabs Overview, Roadmap, Settings. Every block is a bordered panel on one 3-column grid with equal gaps, and panels in a row share a height. Overview has a main column and a GitHub-style right sidebar that runs the full height. Main: Last 7 days and Next milestone side by side; Last 6 months (26 weeks of square cells that fill the panel width, Monday-first week columns with month and weekday labels; hovering a day shows its date, total and the split by kind; the split bar with its legend and the Less–More key run along the bottom; hovering a segment shows its hours, share and weekly average); Conversations. Sidebar, one panel split by dividers: About (brief, linked folders, repos and notes, BT suggestions dashed with Add and ✕, Edit opens Settings), Next up (open roadmap items), Timeline grouped by day. There is no separate Activity tab. Conversations: the latest 3, chats with a speech-bubble icon and Inbox-started threads with a tray icon. See all expands the panel in place to every linked conversation with last-message previews and an All / Chats / From Inbox filter, and Show less collapses it; there is no Conversations tab. Rows open the thread. Roadmap tab: one panel per milestone with a progress bar, open items first, "Show N done". Settings replaces the Edit project sheet: name, status, type, brief, linked folders, repos and notes, capability switches from the type template, and Archive. |

Side lists are 280 pt, resizable 240 to 360, hidden with ⌃⌘S (the standard macOS sidebar shortcut). Each list has its own search field. There is no global ⌘K bar (**owner**).

## Chat composer

The same composer is used for Chat and the Inbox pitch reply. The input box holds only the text, Attach and Send. In Chat, an arrow beside Send opens a menu with Send to Firefly (**owner**, 2026-12-24). Below it sits a tray tucked under the box (**owner**): model chip, a divider, the reasoning effort chip, and the context meter on the right, a small ring that turns amber from 80%. Clicking it shows the tokens used, the window and the percentage. It is hidden until a reply reports them (**owner**, 2026-12-24). Clicking the model chip opens the model picker, modeled on T3 Code (**owner**): a left rail with Favorites, then one icon per provider (the current model's provider is marked); a search field that searches every model across providers; rows with the model name, its provider, a ⌘1–9 shortcut (active only while the picker is open, so it does not clash with tab switching) and a star to favorite it; the effort levels of the picked model in a column on the right; and a footer with Manage usage, which opens Settings › Providers. Clicking a model or a level leaves the picker open; Return in the search field picks the first match and closes it. Providers are shown with their logos, and there is no "Default" model (**owner**, 2026-12-24). Provider usage lives at the bottom of the Chat side list: each connected provider gets its own block with session and weekly bars and percentages; bars turn amber past 60%; clicking the block opens Settings › Providers (**owner**).

Reasoning effort is its own chip, right of the model chip in the tray, with a gauge icon and the current level (**owner**). It opens a dropdown headed Reasoning: Low, Medium, High (marked Default), Extra High, Max, Ultra. The list shows only the levels the selected model supports.

After another divider comes the permission chip: the mode's icon and name, then the chat's folder ("Read-only · bt-assistant"), or "No folder". It opens a menu, also on ⇧⌘A, with each mode and a line about it, then the folder (**owner**, 2026-12-24). Temporary chats don't have it. A command or change that needs approval shows as a card in the conversation, like Inbox's permission card; a message typed while it waits denies it and is passed on as the reason. The card also shows what "Always allow in this project" would cover, when the provider suggests a rule. The same card shows in Inbox under All and Approvals, and counts in the tab. Picking another folder puts the chat back in Read-only. The menu warns when the folder isn't in a git repository or has uncommitted changes. See the [design](../../docs/superpowers/specs/2026-12-24-chat-permission-modes-design.md).

Edit, Ask again and Copy appear under a message only while the pointer or the keyboard is on it. The steps BT took are in a quieter gray than other secondary text and turn amber when one fails or is refused (**owner**, 2026-12-24).

A temporary chat uses the same box and replies. Dashed lines mark it: around the owner's messages, under the title and around the timer on its empty page (**owner**, 2026-12-24).

## Project sheet

One sheet for creating and editing a project, attached below the top bar. Fields: name, status, brief (BT reads it at the start of every chat in the project), linked folders, linked GitHub repositories. Edit adds Archive project; create swaps Save for Create project. The same sheet opens from Projects › a project › Overview.

## Settings

Approved 2026-12-21; mockup `settings/settings.html`. Own window from BT → Settings… or ⌘, (**owner**). Layout like System Settings: a sidebar with search and icon rows (amber dot when a section needs attention, such as a disconnected source or an old backup), grouped rows on the right with switches and menus right-aligned. Integrations is one row per service with Read, Change and Watch switches ("–" where unavailable). Rules that can't be turned off show a lock and "Required". Automations, Memory and Skills are lists with pause switches or a ⋯ menu; new ones are made by asking BT in Chat. Sidebar sections: General, Home schedule, Providers, Integrations, Permissions, Notifications and quiet hours, Automations, Memory, Skills, Backup and updates. BT Dev adds Developer.

## Notifications

Approved 2026-12-21; mockup `notifications/notifications.html`. Standard macOS banners; clicking one opens its subject. Buttons only for yes/no decisions (**owner**): Approval has Allow once and Deny (Time Sensitive); Deadline has only "Remind me in 1 hour", and focus is never started from a banner; Source problem has Reconnect… (opens Settings › Integrations). Pitch, Priority change and After focus have no buttons. Routine banners wait during a focus session and arrive as one "N things came in while you focused" summary. Priority changes come through quiet hours. Notification Center groups BT's banners by thread: Approvals and deadlines, Inbox, Briefings (delivered quietly).

## Ways in

| Entry | Lands on |
| --- | --- |
| Dock or app launch | Home |
| Notification | Its subject: the Inbox item, conversation, event or focus summary |
| Menu bar extra | Glance panel; each row opens its subject in the main window |
| Home chat box | New conversation in Chat, unassigned unless BT suggests a project |
| Focus pill in the top bar | Focus |
| Home bottom boxes | Focus, the latest item's subject, Inbox |

## Menu bar extra

Prototype: [menubar/menubar.html](menubar/menubar.html). The icon is the BT wordmark and never changes: no badge, no countdown. The dropdown is compact (290 pt wide, about 330 pt tall, menu-sized type) and has no chat field (**owner**). It has three parts:

1. **Hero:** the single most important item, ranked on the Mac from time, activity and stored priorities, never by starting a model turn. A big numeral, one line of what, one line of context and at most two buttons. Candidates: running focus timer (time left, task, progress bar, Pause and End session), event within 15 minutes (minutes until, place, Open in Calendar), pitch waiting (count, title, Review), active coding session.
2. **Permanent rows** (**owner**), always in this order and always shown, even with nothing to report: Inbox count ("Inbox is clear"), the next event on the calendar ("Nothing else on your calendar today"), the next assignment or commitment due ("Nothing due"). BT suggestions are not listed. Below them, errors appear only when something is wrong: a stale or missing source, Firefly offline, in amber with Fix. Every row opens its subject in the main window.
3. **Footer:** Open BT (⌘O), Settings… (⌘,), Quit BT (⌘Q).

When nothing outranks the rest, the hero falls back to the next deadline countdown. When nothing is due either, it reads "All clear" and names the next event.

## Cross-links

- A pitch's first reply adds the same thread to Chat; both entry points show the same conversation.
- An event opened from Home or a notification opens Calendar Day with the inspector on that event.
- "Ask BT about this week" opens a new chat in the Calendar project, with a chip for the week and the selected event. Each request is its own thread, so no thread's context fills up.
- In any chat, BT can answer a calendar question with a read-only mini day or week view, proposals hatched, followed by the proposals card and "Open in Calendar". A proposal exists once (required in the app): approving, removing or dragging it in Calendar updates the card in Chat, and approving it in Chat removes it from the Calendar sidebar.
- A project mentioned anywhere opens Projects › that project.

## Keyboard

⌘1 to ⌘6 switch tabs. ⌘N new chat, ⇧⌘N temporary chat, ⌘F search the current screen, ⌃⌘S toggle the side list, ⌘T go to today in Calendar, ⌘, Settings.

## Design system and flows

Tokens and components: `system/tokens.css`, `system/design-system.html`, `system/tokens.md` (approved 2026-12-21). End-to-end flows across the approved screens: `flows/index.html` (Morning, Coding approval, Evening, Talking to BT).
