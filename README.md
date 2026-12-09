# wrong-number

Talk to Claude Code sessions on your own computer from a Matrix chat app, such as Element on your phone. Each
chat is its own Claude Code session with the same tools, settings and folders as one started in a terminal.
Permission prompts and questions arrive in the chat, and scripts can message you when something is ready.

```
You (lobby):        new site fixes in ~/Apps/site
wrong-number:        Opened site fixes. Look for it in your chat list.

You (site fixes):   The contact form sends twice. Find out why and fix it.
wrong-number:        → Bash: grep -rn "submit" src/
wrong-number:        Allow Edit? src/form.js  ...  Reply yes, no, or always.
You:                yes
Claude:             Fixed: the handler was attached twice. Tests pass. Want me to open a PR?
```

## Features

- **One chat per session.** Each session shows up as its own conversation in your chat list. Open new ones from
  the lobby (`new NAME in FOLDER`), or invite the bot to a new unencrypted room from your app.
- **Full Claude Code.** Every chat runs the real `claude` command on your computer, so it loads your CLAUDE.md
  files, memory, MCP servers, skills and permission rules, exactly as a terminal session does.
- **Photos, files and voice.** Send a photo and Claude sees it. Send a PDF or any other file and it is saved on
  your computer for Claude to open. English voice messages are transcribed on your computer (nothing is sent
  anywhere else), and you see what was heard. Claude sends files back with `wrong-number send`, and images show
  inline.
- **Reply to point at something.** Reply to one of Claude's messages, a progress line, a file or your own message
  and write "do this one in TypeScript": Claude gets the message you replied to with your words, so it knows
  which one you mean.
- **Permission prompts in the chat.** Tap 👍 or 👎, or reply `yes`, `no` or `always`. A yes with only words such
  as please, thanks, go ahead or do it (`yes please`, `ok go ahead`, `Yep 👍`) is a yes too. Any other reply,
  like `yes but not the lockfile`, is a no, Claude gets your words as the reason, and the prompt is marked that
  way. When Claude Code would offer "Yes, and don't ask again" in a
  terminal, the prompt offers it too (🔁 or `this`) and lists exactly what it allows, such as
  `Bash(git status:*)` for as long as the chat runs. Claude's multiple-choice questions arrive as numbered lists
  you can tap, and single-choice ones also as a poll you can vote in. Long edits come with the whole change attached as
  a `.diff` file.
- **Polls.** Post a poll in a chat and Claude votes in it. If it has a reason, it adds one short reply.
- **Trust a chat for a while.** `!trust 30m` lets permission prompts in one chat through by themselves, for up
  to 2 hours. Each one is still posted quietly as a record. Plans, Claude's questions, prompts with a ⚠ warning,
  file changes outside the chat's folder or to settings and start-up files (every file change when the chat
  works in your home folder), and commands that mention wrong-number, Claude's settings or sudo are still asked.
  Other commands are let through, and they can change anything you can.
- **One progress message per turn.** Claude's steps show in a single message that updates as it works, and it
  doesn't buzz your phone. Replies and questions do.
- **You decide what buzzes.** `!mute` stops a chat's replies buzzing your phone (questions still do), and
  `!mute all` silences it completely. `quiet 23-08` in the lobby keeps every chat quiet at night. With
  `buzz_after_seconds` set, only turns that took a while buzz, once, when they finish. `!buzz done` does that
  per chat for every turn: only the end buzzes (and questions waiting for you). When quiet hours end, one lobby
  message sums up what happened meanwhile, with links to the chats.
- **Everything at a glance.** `status` in the lobby shows every chat in one message: what each is doing, for how
  long, its model and mode, and whether it is muted.
- **Watch each subagent.** Subagents Claude starts show in the progress message with what each is doing, and
  each also gets its own chat, named after its parent (`Site fix › 2. Find the auth code`). It shows the task
  Claude gave it, its steps as it works, its report and how it ended, and it never buzzes. `!agents` lists them,
  `!agent N` shows what one reported, `!agent N stop` stops just that one (or a background command) while the
  rest carry on, and `!agents close` closes the chats of finished ones. They close with their chat.
  `subagent_chats = false` keeps only the progress lines.
- **Side questions.** `/btw what was that file called?` asks Claude a quick question while it keeps working, as
  in Claude Code. The answer comes as a reply to your question and doesn't go into the conversation.
- **Spoken replies.** Send a voice message and the answer comes back as a voice message too, made on your
  computer, as well as in text. `!voice on` in a chat speaks every reply there, typed questions too, until
  `!voice off`.
- **Per-chat model, mode and effort.** `!model opus` or `!mode plan` changes one chat without a restart.
  `!effort low` or `!effort max` sets how hard Claude thinks in that chat. `!usage` shows how much of your Claude
  limits is used.
- **MCP servers at a glance.** `!mcp` shows whether each MCP server (connector) is connected, and a chat says when
  one failed or needs signing in as Claude starts. `!mcp reconnect NAME` retries one.
- **Context and cost.** The `✓ Done` line ends with how full Claude's context is, like `· 42% context`, and on
  API billing what the turn cost. Near auto-compact one quiet note says so, and a note tells you when the
  conversation was compacted. `!context` shows what fills the context.
- **See the screen.** `!screen` sends a screenshot of the computer's screen into the chat, and `!screen window`
  the active window.
- **Search your chats.** `find contact form` in the lobby searches what you and Claude said in every chat and
  mirror chat, newest first.
- **Messages at set points.** `wrong-number notify "PR #12 is ready"` posts into a chat from any script, cron job or
  Claude itself. `--wake` also hands the message to Claude, so it can act on it.
- **Carry on anywhere.** Sessions are saved as usual: `claude --resume` opens a chat's session in a terminal, and
  `resume SESSION-ID` in the lobby opens a terminal session as a chat (a copy, if it still runs on the
  computer; a session that already has an open chat is refused).
- **Terminal and phone together.** `wrong-number open` starts a chat you can type into from the terminal and from
  your phone at once. Questions are answered from your phone: any Claude session on the computer could type into
  the terminal side, so lines from there go to Claude as messages but never answer a question or change a setting.
- **See your other sessions.** Claude sessions you start on the computer yourself, in a terminal or with Remote
  Control, each get a read-only chat that follows what they do. When one stops at a permission prompt or a
  question, its chat buzzes you, with a link that opens the session in the Claude app if Remote Control is on.
  `!take` carries one on in the chat.
- **No invites to accept (Linux, optional).** `wrong-number auto-join setup` prints the steps to install a
  helper, running as its own system user, that accepts the bot's invites for you, and leaves chats the bot
  closed a moment after closing, so they go from your list. See [SETUP.md](docs/SETUP.md) for how its key is
  kept away from Claude and when that holds.
- **Easy to tell apart.** Each chat gets its own picture, one of 30 animals handed out in turn, and Claude
  takes the chat's name in it, so "typing" shows which chat is busy.
- **Follows your Claude account.** Sign Claude Code in to another account and open chats move to it, each when it
  is idle, with a note in the chat.
- **Light on memory.** Quiet chats are put to sleep after 30 minutes and wake up on your next message, with the
  conversation intact. Past four running chats, the quietest idle one is put to sleep. A busy chat, or one with a
  background subagent still working, is never stopped.
- **Only you.** The bot obeys one Matrix account, yours, and ignores everyone else. If anyone else joins a chat's
  room, the chat is closed, because they would see everything in it.

## Install

You need Claude Code (`claude`) installed and signed in, and a Matrix account for the bot. [docs/SETUP.md](docs/SETUP.md)
shows how to run a small private Matrix server on your own computer, reachable only over Tailscale.

Windows:

```
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.ps1 | iex"
```

Linux / macOS:

```
curl -LsSf https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.sh | sh
```

Or download `install.cmd` (Windows) or `install.command` (macOS) from the
[latest release](https://github.com/onetrickpony1/wrong-number/releases/latest) and double-click it. Run the same
line, or the same file, again to update.

The installer includes voice messages. About 500 MB of speech model is downloaded on the first voice message.

## Use

```
wrong-number setup     # sign the bot in and create the lobby chat
wrong-number run       # run the bridge; leave it running (docs/SETUP.md has a background service)
```

Accept the lobby invite in your app and send `help`.

In the lobby:

| Command | What it does |
|---|---|
| `new NAME` | opens a new chat; add `in FOLDER` to start in that folder. A bare folder name works (`new fix in site`): it is looked up in your `folders` shortcuts and in `~/Apps`, `~/Projects`, `~/src`, `~/code` and your default folder, and the lobby says which folder it picked. Plain `new` opens `Chat N`, which gets a short title made from your first message after its first reply (never a name you gave or changed; see `auto_title`) |
| `new NAME in FOLDER: MESSAGE` | opens the chat and starts Claude on the message at once. Without a folder, put the name in quotes (`new "form bug": MESSAGE`) or leave it out (`new: MESSAGE`); a colon in a plain name (`new Bug: login page`) stays part of the name |
| `recent`, `resume N` | lists the last 10 Claude sessions on this computer (title, folder, age, open or running), opens number N |
| `resume SESSION-ID [NAME]` | opens a chat on an existing session |
| `list` | shows your chats and what each is doing |
| `find TEXT` | searches what you and Claude said in all chats, newest first |
| `screen`, `screen window` | sends a screenshot of the whole screen, or of the active window |
| `status` | every chat and mirror chat in one message: state, current step, time, model, mode, muted |
| `quiet 23-08`, `quiet off` | nothing buzzes your phone during those hours (the computer's clock), questions included; when they end, one message sums up what happened |
| `close NAME` | ends a chat; its session stays on disk |
| `close idle` | ends every chat unused for an hour, every finished subagent chat and every mirror chat whose session stopped (chats unused for 3 days close by themselves) |
| `clear` | swaps the lobby for a new, empty one; the bot leaves the old one (with auto-join it leaves your list too, otherwise leave it yourself), and chats stay open |

In a terminal on the computer:

```
wrong-number open              # a new chat for this folder, used here and on your phone at once
wrong-number open --chat NAME  # join an open chat from the terminal
```

Type in either place: both see everything, but questions are answered from your phone (see HOW-IT-WORKS.md). Claude sessions you start
with plain `claude` (in a terminal or with Remote Control) get a read-only "🖥" chat each; send `!take` there
to carry one on as a normal chat, or `!link` for the Remote Control link that opens it in the Claude app.

In a chat:

| Command | What it does |
|---|---|
| `!stop` | interrupts Claude, and answers no to a waiting question |
| `!agents`, `!agent N` | lists subagents and background tasks, shows what one reported |
| `!agent N stop` | stops just that subagent or background task (`!stop` in a subagent's own chat does the same) |
| `!agents close` | closes the chats of subagents that finished |
| `/btw QUESTION` | a quick side question, answered without stopping Claude or adding to the conversation |
| `!model NAME`, `!mode NAME` | switches model or permission mode for this chat |
| `!effort LEVEL` | sets the thinking effort for this chat: `low`, `medium`, `high`, `xhigh`, `max` or `default` |
| `!mcp`, `!mcp reconnect NAME` | shows each MCP server and whether it is connected, retries one |
| `!usage` | shows how much of your Claude limits is used |
| `!context` | shows how full Claude's context is and what fills it (`/compact` compacts it now) |
| `!voice on`, `!voice off`, `!voice` | speaks every reply in this chat as a voice message, stops, or shows which |
| `!mute`, `!mute all`, `!unmute` | replies stop buzzing (questions still do), nothing buzzes, back to normal |
| `!fork NAME` | opens a new chat on a copy of this conversation; the two carry on separately |
| `!new NAME` | opens a fresh chat in this chat's folder |
| `!buzz done`, `!buzz all`, `!buzz default` | only the end of each turn buzzes (and questions), every reply buzzes, as the config says; `!buzz` shows it |
| `!restart` | restarts Claude with the conversation intact |
| `!trust 10m`, `!trust off` | allows permission prompts here by themselves for a while (up to 2 hours), each posted as a record |
| `!diff` | shows what changed in the chat's folder (a git summary, and the full diff as a file) |
| `!retry` | sends your last message to Claude again (after a crash, an error or a `!stop`) |
| `!get PATH` | sends you a file from the computer: a path in the chat's folder or a full path. Keys, `.env` files and wrong-number's settings are refused unless you send `!get --force PATH` |
| `!screen`, `!screen window` | sends a screenshot of the whole screen, or of the active window |
| `!status`, `!close` | shows the folder and session ID, ends the chat (with auto-join it leaves your list a moment later, otherwise leave it in your app) |

Everything else goes to Claude. A mistyped command such as `!stpo` gets "Did you mean `!stop`?" and is not sent
to Claude; start a message with `!!` and a letter to send it to Claude as `!word`. A typo in the lobby gets a
short "did you mean" line too. In a normal chat (not a mirror or subagent chat), editing a command you sent runs the
edited command (not `/btw`, `!fork`, `!new` or `!screen`); other edits don't reach Claude, so send the fixed text as a
new message. In the lobby an edit only reruns commands that show things (`list`, `status`, `find`, ...), never `new` or
`resume`.

From scripts:

```
wrong-number notify "Nightly build finished"                  # into the lobby
wrong-number notify --chat "site fixes" "CI is green"         # into one chat
gh pr checks 12 --watch && wrong-number notify --wake "PR #12 checks passed"
wrong-number send screenshot.png --caption "The new header"   # a file into the chat
```

Inside a chat, Claude already knows about `wrong-number notify`: ask it to "tell me when the PR is ready" and it
starts a detached watcher that messages you, even if the chat has gone to sleep by then.

## Notes

- **Anyone who controls your Matrix account controls your computer.** Use a strong password, and prefer a private
  server you run yourself.
- wrong-number doesn't support end-to-end encryption. Chats it opens are unencrypted, and it leaves encrypted rooms
  with a message saying why. On a server that runs on your own computer and is reachable only over Tailscale,
  messages never leave your devices.
- Linux and Windows are supported. macOS is tested in CI but not used day to day.
- Answers to a question count only when they arrive after it, so a "yes" you wrote to something else never approves
  a request. A reply (the app's Reply) counts only on the question itself. Spoken answers must be a plain "yes" or
  "no".
- More detail: [docs/SETUP.md](docs/SETUP.md), [docs/CONFIGURATION.md](docs/CONFIGURATION.md),
  [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). The chat pictures are drawn from Noto Color Emoji (SIL Open Font
License 1.1) by `scripts/make_pictures.py`.
