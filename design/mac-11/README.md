# BT Mac 11 design

Design for the Mac 11 redesign of BT. Everything here is a design artifact: the HTML files are throwaway prototypes, and the production app stays native SwiftUI. All screens were approved by the owner on 2026-12-20 and 2026-12-21.

## What to open

| Deliverable | File |
| --- | --- |
| Design spec: navigation, layout and behavior of every screen | [navigation.md](navigation.md) |
| Developer handoff: SwiftUI structure, states, data and open questions | [HANDOFF.md](HANDOFF.md) |
| Design system: tokens and components | [system/design-system.html](system/design-system.html), with [system/tokens.md](system/tokens.md) for the SwiftUI mapping and [system/tokens.css](system/tokens.css) for the values |
| Interactive flows across the screens | [flows/index.html](flows/index.html) |
| Product context | [PRODUCT.md](PRODUCT.md) |

## Approved screen mockups

| Screen | Mockup |
| --- | --- |
| Home (morning, afternoon, evening) | [home/home-morning.html](home/home-morning.html), [home/home.html](home/home.html), [home/home-evening.html](home/home-evening.html) |
| Inbox | [inbox/inbox.html](inbox/inbox.html) |
| Chat | [nav/shell.html#chat](nav/shell.html) |
| Calendar | [calendar/calendar.html](calendar/calendar.html) |
| Focus | [focus/focus.html](focus/focus.html) |
| Projects | [projects/projects.html](projects/projects.html) |
| Settings window | [settings/settings.html](settings/settings.html) |
| Menu bar extra | [menubar/menubar.html](menubar/menubar.html) |
| Notifications | [notifications/notifications.html](notifications/notifications.html) |

Chat has a prototype for several chats at once and the queued message: [chat/several-chats.html](chat/several-chats.html), with its [design](../../docs/superpowers/specs/2026-12-27-several-chats-design.md).

Inbox has a prototype that may replace its approved mockup: [inbox/proactive.html](inbox/proactive.html), with its [draft design](../../docs/superpowers/specs/2027-01-01-proactive-inbox-design.md).

Every mockup's tab bar links to the others. Most accept URL parameters that open a specific state; [HANDOFF.md](HANDOFF.md) lists them.

Open the files in a browser. They load Bricolage Grotesque from Google Fonts, so text falls back to a system font when offline.
