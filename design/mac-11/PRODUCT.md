# Product

<!-- impeccable:product-schema 1 -->

## Platform

macos

Native macOS app in SwiftUI. Impeccable's platform field has no macOS value; HTML prototypes in this folder are disposable design artifacts, never production code.

## Users

One owner: a university student and software builder who runs several projects (software, startup, academic) at once. The owner opens BT on their Mac throughout the day to see what changed, decide what to do next, plan study and project time, and talk to an AI without leaving for Claude.app or ChatGPT.

## Product Purpose

BT is a personal AI assistant that helps its owner decide what to do next. Mac 11 succeeds when the installed app replaces Apple Calendar for routine scheduling, replaces provider apps for non-programming AI chat, and gives real reasons to open it during the day (morning briefing, proactive pitches, focus sessions, project recommendations).

Adoption targets over a 14-day trial: 80% of non-programming AI conversations in BT, 90% of routine calendar interactions, briefing reviewed on 10 of 14 days, 80% of proactive interventions rated useful, 75% of project/study days supported.

## Positioning

One assistant that knows the owner's calendar, projects, vault, mail and focus history, runs on their own Claude and ChatGPT subscriptions, and proposes changes the owner approves rather than making them silently.

## Operating Context

- Destinations: Home, Inbox, Chat, Calendar, Focus, Projects, Settings. Plus menu bar extra and notifications.
- Home opens first and changes emphasis by time: morning briefing (5 AM to noon), remaining timeline and free intervals (noon to 5 PM), projects, time spent, tomorrow's deadlines and "What should I work on?" (5 PM to 5 AM).
- Proactive pitches and approvals live in a chronological Inbox; each pitch has its own reviewable thread that joins Chat on first reply. Approve whole batches, groups or single operations.
- Chat: manual model picker across Claude and Codex with provider icons and separate reasoning effort (T3 Code as interaction reference), attachments, @ mentions, branches on edit, collapsible agent activity, temporary chats.
- Calendar: opens to Week; Day and Month; drag and resize; tentative BT proposals shown apart from saved events; approve a subset.
- Focus: Pomodoro with project and editable checklist; silent intermediate transitions; final summary.
- Projects: one sortable table by recent activity; detail with time spent, next milestone, roadmap, linked resources and conversations.
- Sources: EventKit, Obsidian vault, GitHub, Gmail, weather. Firefly (home server) runs background work; the Mac runs interactive turns. Offline states and stale sources must be visible.

## Capabilities and Constraints

- Every assistant-proposed calendar change needs approval. Never fabricate provider details. Stale or missing sources must never look like a free day.
- Feasible in SwiftUI. Current deployment target macOS 14 (raising it is open).
- Voice and iPhone are out of scope for Mac 11.

## Brand Commitments

- Name: BT. Personality is BT-7274 from Titanfall 2, expressed in copy only: short declarative sentences, calm, direct, occasional "Pilot". No visual references to Titanfall, HUDs or military styling (owner decision, 2026-12-21).
- Fully custom visual world, not stock macOS styling, built on native mechanics (windows, text input, menus, keyboard, VoiceOver) (owner decision, 2026-12-21).
- Dark only (owner decision, 2026-12-21).
- Owner references: Claude app, Raycast, Dia (motion that makes it feel alive). From dashboard images: big numerals, modern look, visual aids so the UI is not a wall of text. Rejected: tile/bento dashboards with a card per metric, decorative gradients, generic AI dashboard look.
- The previous "Sand Grid" design is an anti-reference: sand palette, dashed grid of equal-weight cells, mono label on every cell, 96pt greeting.

## Evidence on Hand

Product specification, architecture and acceptance docs in `docs/superpowers/specs/2026-12-20-mac-11-*.md`. Personality in `server/bt/personality/SOUL.md`. All mockup content is illustrative sample data drawn from the spec.

## Product Principles

1. Show what changed and what to do next before asking for input.
2. One most-important thing at a time; hierarchy over density.
3. BT proposes, the owner approves; every proposal is inspectable and partially approvable.
4. Familiar mechanics, owned look: never make the owner relearn how a calendar or chat works.
5. Honest state: stale, offline, pending and failed are always visible.

## Accessibility & Inclusion

Full keyboard navigation, VoiceOver labels, Reduce Motion fallbacks for every animation, text contrast at WCAG AA minimum on the dark ground, Dynamic Type-like scaling where macOS allows.
