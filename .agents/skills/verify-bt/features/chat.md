# Chat

Chat holds conversations with Claude or Codex. The Mac runs each turn, and the server saves it.

## Sub-features

- `chat-send`: a new conversation, a reply and a follow-up that remembers it.
- `chat-several`: several chats that answer at once, with their statuses in the side list.
- `chat-queue`: one message that waits for the reply before it.
- `chat-title`: the name a new chat gets after its first reply, and renaming.
- `chat-model`: picking a model and reasoning effort.
- `chat-recover`: quitting in the middle of a reply.
- `chat-files`: attaching a file.
- `chat-folder`: working in a folder, with a permission question.
- `chat-temporary`: a chat that isn't saved.
- `chat-job`: handing a message to Firefly, and the steps under its result.

## How to get to it (user POV)

- Click the Chat tab or press ⌘3. New chat is in the side list, in File › New Chat and on ⌘N.
- Send from Home's message box.

## Driving it with bt-verify

Preconditions: `$B ui press Chat` has opened the screen.

- **Pick Haiku.** `$B ui press "Model," --role Button`, `$B ui wait "Haiku 5.5, Claude"`, `$B ui press "Haiku 5.5, Claude"`, then `$B ui press "Model," --role Button` again to close the list. The button reads "Model, Haiku 5.5".
- **Send.** `$B ui set "Message BT" "Remember the word lantern. Reply with one word: ok"`, then `$B ui press Send --role Button`. Stop appears while the reply runs.
- **Wait for the end.** `$B ui wait '"Stop"' --timeout 5`, then `$B ui wait '"Stop"' gone --timeout 60`.
- **Follow up.** Send "What word did I ask you to remember?" the same way. The reply says lantern.
- **Check what was saved.** `sqlite3 -readonly "$($B info db)" "select role, text from turns"` lists each message once.
- **Title.** A second or two after a new chat's first reply, `sqlite3 -readonly "$($B info db)" "select label from sessions"` has a short title, and `$B logs` has one `title run` line. The heading and the list show it by themselves. Later replies add no `title run` line.
- **Rename.** `$B ui press "NAME, " --role Button --action AXShowMenu` opens the row's menu, although it reports an error. Press "Rename…", then `$B ui set "Chat title" "New name"`, `$B ui front` and `$B ui key return`. Esc keeps the old name. The owner double-clicks the title in the list, a search result, the heading or Home, which takes a real pointer: the driver has no double-click. With the server stopped, "wasn't renamed" shows above the list.
- **Come back later.** Run `$B restart both` and open Chat. It starts on a new chat. Press the conversation's name in the side list, check the heading, and ask for the word again.
- **Quit in the middle.** Send "Write a 300 word story.", wait for Stop, then run `$B restart app` and open Chat. It says "BT was cut off before it could answer", keeps the earlier messages and accepts a new one.
- **Several chats.** Send a long message, press New chat and send another. Each row in the side list says "Working" in place of its time. When a reply ends while another chat is open, its row says "Done" or "Failed" until you open it. Stop ends only the chat on screen. In chats with a folder, a row says "Approval" while its question waits, and Inbox lists the questions from all of them.
- **Queue a follow-up.** While a reply runs, write in the box and press "Queue message". A dashed bubble named "Queued message, not sent" appears last in the thread, and goes out when the reply is saved. "Edit queued message" moves it into the box, where the button becomes "Update queued message". With an empty box while BT answers there is only Stop.
- **Pause it.** Press Stop, or run `$B restart app`, with a message queued. It stays, "Send now" shows under it, and the button beside the empty box is "Resume". A new message goes first, and the queued one follows by itself.
- **Attach a file.** `$B ui press "Attach files"`, then the file panel steps in [SKILL.md](../SKILL.md#drive). "note.txt, Ready" shows above the message box. Ask something only the file answers.
- **Work in a folder.** Make a scratch folder. `$B ui press "Files and permissions"`, `$B ui press "Choose a folder"`, then the panel steps, ending with Choose. The button reads "Read-only · " and the folder's name. Ask for a new file. "Allow this change?" appears. Press "Allow once" and read the file on disk. Repeat with Deny and check there's no file.
- **Temporary chat.** `$B ui press "Temporary chat"`. The heading reads "Temporary chat" with "Not saved". Send a message, press "Close and discard", and check that `turns` has no new row.
- **Send a job.** Write "Search your memories for my seat preference, then save a memory that I prefer window seats. Answer in one sentence.", then `$B ui press "Other ways to send"` and `$B ui press "Send to Firefly" --role MenuItem`. A job uses Claude's default model, not the one picked. After "Waiting for your approval in Inbox.", press "Allow once" or Deny. The result starts with "Finished on Firefly". Press "Worked on this" over it: it lists the search, then "Saved a memory" or "You didn't allow saving a memory".
- **Proof.** Take `$B ui shot` with a reply that has a heading, a table and a code block. No mockup covers Chat alone, so compare with `design/mac-11/flows/index.html` and `design/mac-11/system/design-system.html`.

## Gotchas

- BT reopens a conversation after a restart only if its reply was cut off. Check the heading before a follow-up, or it goes to a new chat.
- Just after `up` the button reads "Model, Claude" and the list is empty until the CLI answers.
- The model list stays open after a choice, and it takes over ⌘1 to ⌘9 and turns off the Go menu until it closes.
- A new chat starts on the last model picked. A new run starts on Claude's default, which costs more than Haiku.
- For a moment after sending, the message box's accessibility value can still hold the old text. The screenshot shows it empty.
- `$B ui shot` fails while a popover is open and BT is on a Space that isn't showing. Close the popover or run `$B ui front`.
- "Reply with X" puts X in your own message, so match the reply with `'="X"'`.
