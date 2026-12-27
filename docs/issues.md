# Owner's review of the Mac app

The owner tried the new Mac app (Mac 11, in BT Dev) and wrote down what was wrong. The numbered text is the owner's own. The bold line under each item says what happened to it. The [roadmap](ROADMAP.md) sets the order of the open ones.

## What's left

As of December 25, 2026, 18 of the 20 items are done and 2 are open. The open ones, in the order they'll be done:

1. Home 2, the owner's second review.
2. Inbox 1, starting with a short design for approval.

## Inbox

1. I think the intended purpose of Inbox is incorrect. Right now, inbox is just where requests from models land. Instead, it should mirror the funcitonality of Claude Duet and ChatGPT Dots, having a pro-active agent that runs without needing me to constantly prompt it. For example, Claude Duet runs each hour, checking my email, teams, calendar, etc. and reaches out when somethign changes, needs my attention, or I've asked it to inform/remind me about something. We need to rework Inbox to allow for this.

The UI should feel like an informal text conversation between me and the model. I don't want to have to worry about context, threads, agents, etc. The inbox should manage all of that in the background.

- **Open.** It should use Gmail, Calendar and the internet, depending on the task.

## Chat

1. Use the Actual Claude and ChatGPT logos everywhere there's a placeholder orange or white box (eg. Usage, Model picker, settings, etc)
   - **Done.** They're in Chat, the model picker, the usage bars and Settings.
2. Fix the model picker to show newest models (Claude doesn't show Opus and Sonnet 5.6, and shouldn't show the `default` option)
   - **Done.**
3. Fix the model picker to show effort level to the right of the model list, don't close picker when a user just clicks on a model (to allow them to change effort too).
   - **Done.**
4. Remove the `Using Codex * Plus` in the bottom left of model picker.
   - **Done.**
5. Change the `send to firefly` button to be a dropdown from the send button, sending to firefly should be an alternate option to just sending normally.
   - **Done.**
6. Change the Temporary Chat UI to be more obvious that it's a temp chat, without changing the way the input box or model responses look. (Change user messages to have dotted lines, initial chat page can look different, etc)
   - **Done.**
7. UI says `context not reported` before a single message has ever been sent. Remove that and instead put the permissions mode there.
   - **Done.** The text is gone. The four modes control files and commands, with the same settings as the CLIs, working from a folder the owner picks for the chat. See the [design](superpowers/specs/2026-12-24-chat-permission-modes-design.md). It comes with "Always allow in this project" and the rules in Settings › Permissions.
8. There's no option to delete chats, so add a right click interation and a trash icon that appears on hover to delete a chat.
   - **Done.** BT asks first, then stops anything still running in the chat and deletes it from Firefly with its files. Memories and copies made with Fork stay. If Firefly can't be reached, the chat leaves the list right away and is deleted there once Firefly is back. Models have no tool for this.
9. Remove the `i` icon from the edit menu, the subtext already explains editing.
   - **Done.**
10. Bug: BT doesn't find the context window from Codex in my tests.
    - **Done.** BT learned the window only after a turn and forgot it on a restart or model switch. Each reply now brings it, and the Mac keeps it.
11. Change how we show Context. Instead of just showing raw numbers like `1k context`, show the context using a small circle or bar that fills with context and clicking on it can expand more details about context window.
    - **Done.**
12. Change the thinking subtext in model responses to be more grayed out and to change colors whenever something, like a tool call, doesn't pass (warns, errors out, etc).
    - **Done.**
13. Make the `edit`, `retry`, and `fork` icons only appear under messages on hover.
    - **Done.**
14. Bugs: models cannot suggest/propose deletion of skills, even upon request. They need this functionality.
    - **Done.** Ask in any chat, with Claude or ChatGPT. The request waits in Inbox with a list of the skill's files, and the skill goes only when you accept. If the skill changes in the meantime, BT asks again. Skills that come with BT can't be deleted.

## Home

1. The home page looks completely different from the design mockups. Review `design/mac-11/home/` and use the mockups there as the source-of-truth for the home page. Drift is not allowed.
   - **Done.** Morning, afternoon and evening each follow their mockup. Parts BT has no data for yet, such as the briefing and the weather, show a dash or a short note.
2. Another review will be needed after the drift is fixed.
   - **Open.**

## Settings

1. Settings page uses too much of Swift's native UI, it doesn't fit in with the rest of BT's MacOS client
   - **Done.** Every section uses Mac 11's own rows, switches, menus and fields.
2. The providers page needs a refresh. Rework the usage to look closer to: ![Usage Design Mockup](usage_design.png) and make the `refresh provider status` a refresh icon on the top right of that element.
   - **Done.** The cards add a marker for how much of the window has passed. The refresh icon also checks BT's server.
3. Remove the Codex-specific portion of the providers page and ensure you can see an equal amount of info for Claude and Codex interchangably.
   - **Done.** Both get the same row and the same Session and Weekly cards on this Mac. BT's server shows both rows, without usage cards. Codex's sign-in is a button in its row. Claude's stays in Terminal, and its row gives the command.
