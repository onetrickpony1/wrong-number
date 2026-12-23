# Using wrong-number

Every command, and what you can do in a chat. [SETUP.md](SETUP.md) covers installing,
[CONFIGURATION.md](CONFIGURATION.md) every setting and [HOW-IT-WORKS.md](HOW-IT-WORKS.md) the details behind each
feature.

These pages describe the newest code. A command your version doesn't know may not be in a release yet: those are
listed under "Unreleased" in the [changelog](../CHANGELOG.md). `wrong-number --version` shows your version, and its tag
on GitHub has the docs that go with it.

## In the lobby

The lobby is the chat `wrong-number setup` made. Send `help` there for a short list.

| Command | What it does |
|---|---|
| `new NAME` | opens a new chat; add `in FOLDER` to start in that folder. A bare folder name works (`new fix in site`): it is looked up in your `folders` shortcuts and in `~/Apps`, `~/Projects`, `~/src`, `~/code` and your default folder, and the lobby says which folder it picked. Two matches, or only close names: you get the choices and no chat opens. Plain `new` opens `Chat N`, which gets a short title made from your first message after its first reply (never a name you gave or changed; see `auto_title`) |
| `new NAME in FOLDER: MESSAGE` | opens the chat and starts Claude on the message at once. Without a folder, put the name in quotes (`new "form bug": MESSAGE`) or leave it out (`new: MESSAGE`); a colon in a plain name (`new Bug: login page`) stays part of the name |
| `recent`, `resume N` | lists the last 10 Claude sessions on this computer (title, folder, age, open or running), opens number N |
| `resume SESSION-ID [NAME]` | opens a chat on an existing session (a copy, if it still runs on the computer; a session that already has an open chat is refused) |
| `list` | shows your chats and what each is doing |
| `status` | every chat and mirror chat in one message: state, current step, time, model, mode, muted |
| `find TEXT` | searches what you and Claude said in all chats and mirror chats, newest first |
| `usage` | shows how much of your Claude limits is used |
| `screen`, `screen window` | sends a screenshot of the whole screen, or of the active window |
| `quiet 23-08`, `quiet off` | nothing buzzes your phone during those hours (the computer's clock), questions included; when they end, one message sums up what happened, with links to the chats. A file from a program waits until then (see [From scripts](#from-scripts)) |
| `close NAME` | ends a chat; its session stays on disk |
| `close idle` | ends every chat unused for an hour, every finished subagent chat and every mirror chat whose session stopped (chats unused for 3 days close by themselves, see `close_idle_days`) |
| `clear` | swaps the lobby for a new, empty one; the bot leaves the old one like a closed chat (see Closing a chat), and chats stay open |

You can also invite the bot to a new unencrypted room from your app: it becomes a new chat.

## In a chat

Send `!help` in a chat for a short list, with what you can just say instead. A [resident chat](CONFIGURATION.md) can add
its own text to it.

| Command | What it does |
|---|---|
| `!stop` | interrupts Claude, and answers no to a waiting question. A message that hasn't reached Claude yet isn't sent, and the chat says so |
| `!retry` | sends your last message to Claude again (after a crash, an error or a `!stop`), voice messages and files too |
| `!restart` | restarts Claude with the conversation intact, so it picks up new tools and MCP servers. Asking Claude to "restart the chat" does the same once its reply is done: it runs `wrong-number restart` |
| `!fresh` | starts a new conversation in this chat and folder. The old session ID is posted, so `claude --resume` still opens it. If Claude is working or waiting for you, it happens once the reply is done, and what you send meanwhile opens the new conversation. You can also just ask Claude to start over: it runs `wrong-number fresh` |
| `!WORD` of your own | a [resident chat](CONFIGURATION.md) can have commands that run a program on your computer; `!help` there lists them |
| `/btw QUESTION` | a quick side question, answered without stopping Claude or adding to the conversation |
| `!agents`, `!agent N` | lists subagents and background tasks, shows what one reported |
| `!agent N stop` | stops just that subagent or background task (`!stop` in a subagent's own chat does the same) |
| `!agents close` | closes the chats of subagents that finished |
| `!fork NAME` | opens a new chat on a copy of this conversation; the two carry on separately |
| `!new NAME` | opens a fresh chat in this chat's folder |
| `!model NAME`, `!mode NAME` | switches model (`opus`, `sonnet`, `haiku` or a full name) or permission mode (`default`, `acceptEdits`, `plan`, `auto`) for this chat |
| `!effort LEVEL` | sets the thinking effort for this chat: `low`, `medium`, `high`, `xhigh`, `max` or `default`. Claude restarts with it once idle |
| `!mcp`, `!mcp reconnect NAME` | shows each MCP server (connector) and whether it is connected, retries one |
| `!usage` | shows how much of your Claude limits is used |
| `!context` | shows how full Claude's context is and what fills it (`/compact` compacts it now) |
| `!trust 10m`, `!trust off` | allows permission prompts here by themselves for a while (up to 2 hours), each posted as a record; see Trust |
| `!diff` | shows what changed in the chat's folder (a git summary, and the full diff as a file) |
| `!get PATH` | sends you a file from the computer: a path in the chat's folder or a full path. Keys, `.env` files and wrong-number's settings are refused unless you send `!get --force PATH` |
| `!screen`, `!screen window` | sends a screenshot of the whole screen, or of the active window |
| `!mute`, `!mute all`, `!unmute` | replies stop buzzing (questions still do), nothing buzzes, back to normal |
| `!buzz done`, `!buzz all`, `!buzz default` | only the end of each turn buzzes (and questions), every reply buzzes, as the config says; `!buzz` shows it |
| `!steps off`, `!steps off 2h`, `!steps on` | hides the messages with Claude's steps in this chat until you turn them on again, or for that long (`30m`, `2h`, `3d`). Replies, questions and permission prompts still come. Works in mirror chats too; `!steps` shows it |
| `!voice on`, `!voice off`, `!voice` | speaks every reply in this chat as a voice message, stops, or shows which |
| `!status` | shows the folder, session ID and state |
| `!close` | ends the chat (`/exit` works too); see Closing a chat |

`!model`, `!mode`, `!effort` and `!mcp` on their own show the current value.

Everything else goes to Claude. A mistyped command such as `!stpo` gets "Did you mean `!stop`?" and is not sent
to Claude; start a message with `!!` and a letter to send it to Claude as `!word`. A typo in the lobby gets a
short "did you mean" line too.

In a normal chat (not a mirror or subagent chat), editing a command you sent runs the edited command (not
`/btw`, `!fork`, `!new` or `!screen`); other edits don't reach Claude, so send the fixed text as a new message.
In the lobby an edit only reruns commands that show things (`list`, `status`, `find`, ...), never `new` or
`resume`.

Reply to one of Claude's messages, a progress line, a file or your own message and Claude gets the message you
replied to with your words, so "do this one in TypeScript" works.

## Permission prompts and questions

Tap 👍 or 👎, or reply `yes`, `no` or `always`. A yes with only a few polite words (`yes please`, `ok go ahead`,
`Yep 👍`) is a yes too. Any other reply, like `yes but not the lockfile`, is a no, and Claude gets your words as
the reason. When Claude Code would offer "Yes, and don't ask again" in a terminal, the prompt offers it too (🔁,
`this` or `this please`) and lists exactly what it allows, such as `Bash(git status:*)`, for as long as the chat
runs. Long edits come with the whole change attached as a `.diff` file.

Claude's multiple-choice questions arrive as numbered lists you can tap, and single-choice ones also as a poll
you can vote in. A poll you post in a chat goes to Claude, and Claude votes in it.

Answers count only when they were sent after the question, so a "yes" you wrote to something else never approves a
request, also when it arrives late. It goes to Claude as a message, and the chat says so. A reply (the app's Reply)
counts only on the question itself. Spoken answers must be a plain "yes" or "no".

### Trust

`!trust 30m` lets permission prompts in one chat through by themselves, for up to 2 hours. Each one is still
posted quietly as a record. Plans, Claude's questions, prompts with a ⚠ warning, file changes outside the chat's
folder or to settings and start-up files (every file change when the chat works in your home folder), and
commands that mention wrong-number, Claude's settings or sudo are still asked. Other commands are let through,
and they can change anything you can. Trust ends by itself, with `!trust off`, when the chat closes or when
wrong-number restarts.

## Notifications

Claude's steps show in one progress message per turn, which doesn't buzz your phone. Replies and questions do.
`!mute`, `!buzz` and `quiet` change that per chat or for every chat, and with `buzz_after_seconds` set only turns
that took a while buzz, once, when they finish. Mute and quiet hours win over `!buzz`.

## Closing a chat

`!close`, `/exit` or `close NAME` ends a chat. Its session stays on disk: `resume SESSION-ID` in the lobby or
`claude --resume` in a terminal opens it again. Chats nobody used for 3 days close by themselves.

A chat you want always open, such as one for notes, goes in `config.toml` as a `[[resident]]` table (see
[CONFIGURATION.md](CONFIGURATION.md#resident-chats)). It never closes for being idle, and if you close it a new one
opens within a minute.

Element X hides a closed chat at once. The bot leaves the room 72 hours later (`close_leave_delay_hours`), so a
phone that was asleep still sees the chat close. With the auto-join helper installed (Linux, see
[SETUP.md](SETUP.md)), you leave with it, and the chat goes from your chat list in every app. Without the helper,
leave the room yourself in your app.

## In a terminal on the computer

```
wrong-number open                      # a new chat for this folder, used here and on your phone at once
wrong-number open ~/Apps/site --name site   # a new chat for that folder, called site
wrong-number open --chat NAME          # join an open chat from the terminal
wrong-number chats                     # list open chats: name, folder and session ID
```

Type in either place: both see everything. Ctrl+D leaves the terminal and keeps the chat open. Questions are
answered from your phone: any Claude session on the computer could type into the terminal side, so lines from
there go to Claude as messages but never answer a question, and only harmless commands run (see
[HOW-IT-WORKS.md](HOW-IT-WORKS.md#terminal-and-phone)).

Claude sessions you start with plain `claude` (in a terminal or with Remote Control) get a read-only "🖥" chat
each. When one stops at a permission prompt or a question, its chat buzzes you. Send `!take` there to carry the
session on as a normal chat, or `!link` for the Remote Control link that opens it in the Claude app.

## From scripts

```
wrong-number notify "Nightly build finished"                  # into the lobby
wrong-number notify --chat "site fixes" "CI is green"         # into one chat
gh pr checks 12 --watch && wrong-number notify --wake "PR #12 checks passed"
wrong-number notify --voice --chat butler "Good morning..."    # also as a voice message
wrong-number send screenshot.png --caption "The new header"   # a file into the chat
wrong-number fresh --chat "site fixes"                        # a new conversation there, once it is idle
wrong-number restart --chat "site fixes"                      # Claude started again there, conversation intact
```

A file always buzzes, so in quiet hours and in a chat on `!mute all` a file sent with `send` waits. A quiet message says
so: tap 📥 under it to get the file at once. Else it comes when quiet hours end, or after `!unmute`. `!get`, `!diff` and
`!screen` always answer at once, as you ask for those yourself.

`--wake` also hands the message to Claude, so it can act on it. Inside a chat, Claude already knows about
`wrong-number notify`: ask it to "tell me when the PR is ready" and it starts a detached watcher that messages
you, even if the chat has gone to sleep by then. A message for a chat that has closed goes to the lobby.
Ask it to "start over" or for "a fresh chat" and it runs `wrong-number fresh`: the new conversation starts after
its reply. Ask it to "restart the chat" or "reload" and it runs `wrong-number restart`, which keeps the
conversation. When it can't tell which you mean, it restarts.

`--react EMOJI` puts a reaction under the message for you to tap, in a chat that has an `on_reaction` program (see
[CONFIGURATION.md](CONFIGURATION.md)):

```
wrong-number notify --chat box --react ✅ --react 💤 --json --fallback "Water the plants. Done or later?" "Water the plants"
{"room": "!abc:example.org", "post": "$xyz", "reactions": ["✅", "💤"]}
wrong-number react '$xyz' ✅      # only ✅ is left under it; with no emoji, nothing is
```

`--json` prints the message's ID, and the reactions that are really there: all of them, or none. With none the
message reads as `--fallback` says. That happens in the lobby, in a chat without `on_reaction` and when the chat server
refuses a reaction. `send` takes the same three options, with the caption as its text. `react` works for 90 days, for
the last 500 such messages, and ends with exit code 2 when it doesn't know the message. When the wrong-number that is
running is from before this, `notify --react` posts nothing and ends with exit code 2.

When a program that Claude runs has posted all there is to say (with `notify` or `send`), Claude can end its turn with
only `[quiet]`: nothing more is posted then, no "Done" line either. When nothing was posted in that turn, `[quiet]`
shows as "OK.", so a question of yours never goes unanswered. The program tells Claude so in what it gives back.

`--voice` also sends the message as a voice message, read the way spoken replies are, with the same `tts_voice`.
It needs the voice extra and `voice_replies`; without them, or when the voice can't be made, only the text goes
(the log says so once). The voice message is made after the text is posted, so `notify` doesn't wait for it. A
voice message can't be sent quietly, so in quiet hours and under `!mute` only the text goes.
