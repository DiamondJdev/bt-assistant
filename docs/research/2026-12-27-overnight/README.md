# Overnight cleanup, 27 December 2026

One night of work on the Mac app, the server and the docs. The goal was 50 fixed issues, docs a newcomer can read, and a Mac app twice as fast. [`decisions.tsv`](decisions.tsv) logs each decision, with the reason and the evidence.

## Speed

`make bench` measures how long the Mac 11 window keeps the main thread busy. It runs the real window with a fake server, in an optimized build. These are medians of five rounds in milliseconds:

| Case | Before | After |
| --- | --- | --- |
| Open a chat with 200 messages | 454 | 52 |
| Leave that chat for Home and come back | 642 | 108 |
| Type a letter in it | 19.2 | 6.0 |
| Receive a piece of a reply in it | 22.4 | 5.2 |
| Receive a piece of a reply in a new chat | 5.3 | 2.4 |
| One second passing in it | 12.4 | 0.2 |
| Scroll up in it, per frame | 2.6 | 2.5 |
| One second passing on Home | 2.5 | 2.5 |
| Scroll up through all 200 messages, in total | 212 | 838 |

"Before" is `6fff723`, the code on main plus the first benchmark. "After" is `cd2ac1a`. Both ran `ClientBenchmark.swift` from `cd2ac1a`, copied over the older one. To repeat it, do the same and run `make bench` in each checkout.

The target was set before the first change: at most half the time for every case at 5 ms or more, and no other case over 10% slower. Reading back through a whole long chat misses it. It costs four times as much as before, in about eight pauses of up to 0.1 seconds. A chat now opens with its newest 20 messages and draws twelve older ones each time the reader gets near, so that work moved from opening the chat to reading back. Opening and then reading all of it takes 890 ms, where it took 666.

This case joined the benchmark late, after a review found that the case it replaced didn't reach the oldest messages. The replaced case is the "jump" in the decision log.

The real app, in profile builds with the same 200-message chat, measured once after `6b5aa9d` and before the later fixes:

| Measure | Before | After |
| --- | --- | --- |
| CPU to open the chat | 1.64 s | 0.13 s |
| CPU over 15 idle seconds in the chat | 0.57 s | 0.05 s |
| CPU over 15 idle seconds on Home | 0.10 s | 0.04 s |
| Memory with the chat open | 291 MB | 130 MB |
| CPU to launch | 0.42 s | 0.38 s |

Launch is not twice as fast.

## Docs

A reader who didn't write the docs answered 14 of 15 questions about BT from them. It had seen `AGENTS.md`, so the test wasn't fully cold. Most of what it found unclear or wrong was fixed. A later review by another model found four more statements that said too much, and those were fixed too. The README's quick start was run from a clean copy up to a real reply.

## Left alone

- The "Do not disturb" switch does nothing yet. Whether to build it or remove it is the owner's call.
- Syncing the Focus timer to its calendar event can replace the number of sessions planned for that event.
- Moving a BT event by more than a month makes a copy.
- Disabled buttons in the old Sand Grid design don't look disabled.

## Fixes and improvements

Each line is one commit, and some cover several faults. Lines marked † repair faults introduced earlier the same night. Without those 6, there are 76 fixes for faults that were on main, 25 commits that save work and 3 that remove or share code.

### Mac app: faults fixed

1. Keep saved plans that can't be read instead of writing over them (`5a7cafa`)
2. Ignore a focus plan of zero minutes in an event (`cd40262`)
3. Name the task on a focus phase that ended while BT was closed (`9c99045`)
4. Keep the current coding session past midnight (`591a30f`)
5. Don't miss coding time written while BT starts (`1841f13`)
6. Refuse to edit a calendar event that is gone (`d3bd4b1`)
7. Show the pitch a link opens even when a filter or search hides it (`394a9d4`)
8. Don't show the last chat's words under a new chat's title on Home (`a4b532f`)
9. Keep an all-day event selected when the calendar reloads (`38daa39`)
10. Give Chat its failed message back when Inbox has the box (`4c3238b`)
11. Save the last words typed before BT quits (`cbeb817`)
12. Keep an approval card when the answer didn't reach the server (`5cceda1`)
13. Forget the old server's requests and a deleted chat's reasoning (`ba991b3`)
14. Stop a list reload from hiding errors and emptying memories (`1086e23`)
15. Don't hold up the next reply while the chat list reloads (`54bc9ca`)
16. Keep a message sent again right after an error on screen (`4f7a578`)
17. Leave the open chat alone when a send in another one fails (`80e3821`)
18. Close a chat connection that sent something unreadable (`aa9a918`)
19. Count every text update of a turn on this Mac in Diagnostics (`9412b3b`)
20. Stop reconnecting without a pause, and follow a server again once it's updated (`923c447`)
21. Keep a newer start of the local runtime when an older one fails (`645605c`)
22. Don't show a timer nobody started as a paused session (`3135dc1`)
23. Offer time before the next event when nothing after it is free (`14ab3c1`)
24. Don't start a new event in the past late in the evening (`9e17f5d`)
25. Say in Month when a day has more deadlines or events than fit (`49c5b90`)
26. Show an event that runs past midnight on both days in Day and Month (`f550241`)
27. Show the chosen day's focused time in its summary, not today's (`cffe4e8`)
28. Keep what was typed when a composer chip is clicked (`6da7cb9`)
29. Keep a paused timer in the menu bar menu, with a way to resume it (`7af720b`)
30. Count down to a deadline in the menu as Home does (`506a0a0`)
31. Follow a time zone change in the shipped window too (`e4fb1f9`)
32. Name the right weekend and week in Code's booking suggestions (`3cddcd6`)
33. Make room for new Code suggestions the day after one was accepted (`15d9f3a`)
34. Count the same term weeks on Today and Code, and never below 1 (`c06f4c4`)
35. Call only classes Class, not every event in the owner's calendars (`2f071e9`)
36. Say how long the break on Focus really is (`d92450b`)
37. Date conversations older than a week instead of naming a weekday (`13d6996`)
38. List a due item once on Home while it's in focus (`7f06aac`)
39. Don't call a saved conversation new while it loads (`41a2577`)
40. Say when a day has no open time instead of offering a busy one (`5e9a3fc`)
41. Keep the unsent Chat message when another chat opens from an Inbox thread (`0d1249e`)
42. Have VoiceOver say which day a Week event is on (`8d73ce8`)
43. Don't ask half-typed server addresses about Codex (`9a1f492`)
44. Keep the focus ring's live part pulsing as it moves on (`437ea43`)
45. Give the normal cursor back when the chat list's divider goes away (`f68cf94`)
46. Open a long chat at its newest message and keep the place while reading back (`6b5aa9d`) †
47. Leave a reader who scrolled up where they are while a reply arrives (`bfca453`)
48. Keep the newest message in view when the window or composer changes size (`3863d51`)
49. Don't move a reader when a reply ends in a chat that was already open (`6d9c792`) †
50. Keep late-evening events and gaps on the day shown, and count hidden all-day events (`340ad03`) †
51. Stop make test from hanging in XCTest before the Swift tests start (`6bcf835`)
52. Don't bring back a request that someone else answered meanwhile (`55885bb`) †
53. Forget a temporary chat's parsed text when it closes (`fdbcb45`) †
54. Scroll to an old message that search found (`48454b9`) †

### Mac app: less work done

55. Add make bench, which measures the Mac 11 window's main-thread time (`6fff723`)
56. Draw only the part of a chat that changed or is near (`b0dbac4`)
57. Don't redraw everything that shows questions for each piece of a reply (`de53042`)
58. Ask both providers for their models at the same time (`a774067`)
59. Work out Inbox's pitches and jobs once per change of the feed (`3c0387a`)
60. Read and write files on messages off the main actor (`d131c01`)
61. Try strings first when reading JSON from the server (`5253c0d`)
62. Look up the current coding session once per change (`aeef16e`)
63. Work out a project's best hours once per draw in Code (`a30fecf`)
64. Convert the BT screen's messages once per draw, not three times (`71c0e1b`)
65. Decode album art once per track, not once a second (`0f19d9c`)
66. Count Home's projects once per draw, not seven times (`f6b30f3`)
67. Don't redraw the menu bar label every second while no timer runs (`403f70f`)
68. Read album art from Music once per track, not on every pause (`6ccc3fd`)
69. Draw older messages twelve at a time, for fewer pauses while reading back (`8af6520`)

### Mac app: code removed or shared

70. Remove calendar code the app doesn't use (`e06977b`)
71. Share the budget loop between the context and its omitted count (`0ae2276`)
72. Remove the old Week sidebar, BT bar and layout nothing shows (`b568be0`)

### Server and web client: faults fixed

73. Keep the Codex app-server when an optional answer is late (`afe0d13`)
74. Let go of a Codex job's provider when its attempt ends (`3c8cd8a`)
75. A job from before a Codex sign-in no longer rejects it (`6cbc4fc`)
76. Open memories by the name search gives, and link to their files (`9c9438b`)
77. Refuse an outside agent's call that lacks a required argument (`4a618d5`)
78. Keep tool arguments and answers out of the log (`f1bda58`)
79. Voice can't open a skill that is for text chats only (`7e2cd53`)
80. Report a memory that isn't there, or a job's incomplete call, as failed (`a9957c6`)
81. Tell a Codex conversation that it runs on Codex (`772f93a`)
82. A blank BT_DB_PATH no longer means a database that is thrown away (`8b2e84d`)
83. Remove the half copy a killed backup leaves (`15b146b`)
84. One failure while BT stops leaves nothing else open (`fc41426`)
85. Say so when BT can't read its memory folder (`b749df5`)
86. End a chat's token and grants when its new session can't open (`3aa4a66`)
87. Give the pod time to close its database when it stops (`18d986c`)
88. Keep sweeping old files when an upload finishes meanwhile (`0800623`)
89. Say that another device is using voice, instead of reconnecting forever (`4f05eda`)
90. Don't mix two conversations after quick clicks in the web client (`cc1c91f`)
91. Keep the voice label on messages after a reload (`1052443`)
92. The dev page lets go of voice when the microphone is refused (`8a6df21`)
93. Make the provider switch smoke test run, and run Claude too (`6dbdca2`)
94. Stop recording a Codex fixture when its turn fails (`1dcda90`)
95. Report an output cap only for calls that have one (`54b6adf`)
96. Count cached input in Claude's prompt size (`4b28466`)
97. One rule BT can't read no longer turns off a folder's other Codex rules (`155a60a`)
98. End a pending Codex sign-in when its app-server is replaced (`96f4e59`)
99. Keep a message sent while the web client loads a chat in order (`ba2fd6a`)
100. End a chat's token when its turn is cancelled while the old session closes (`96c75e1`)

### Server and web client: less work done

101. Check readiness without listing 50 conversations (`54d4ca2`)
102. Close every session at once when BT stops (`1b0cfa4`)
103. Read a job's known actions in one query (`b865bb4`)
104. Index what deleting a chat and a job's actions look up (`6b7c662`)
105. Read the files of a whole conversation in one query (`ffa67de`)
106. A hidden browser tab stops asking whether BT is ready (`aa2415b`)
107. Read and write skill folders without holding up other requests (`1da5a62`)
108. Check Claude and Codex at the same time (`a5e0ce9`)
109. Check a long reply from the Mac once (`bb8d4ed`)
110. Look up memories and skills for a message without holding up other chats (`7a45a0f`)
