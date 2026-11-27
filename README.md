# wrongnumber

Talk to Claude Code sessions on your own computer from a Matrix chat app, such as Element on your phone. Each
chat is its own Claude Code session with the same tools, settings and folders as one started in a terminal.
Permission prompts and questions arrive in the chat, and scripts can message you when something is ready.

```
You (lobby):        new site fixes in ~/Apps/site
wrongnumber:        Opened site fixes. Look for it in your chat list.

You (site fixes):   The contact form sends twice. Find out why and fix it.
wrongnumber:        → Bash: grep -rn "submit" src/
wrongnumber:        Allow Edit? src/form.js  ...  Reply yes, no, or always.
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
  anywhere else), and you see what was heard. Claude sends files back with `wrongnumber send`, and images show
  inline.
- **Permission prompts in the chat.** Tap 👍 or 👎, or reply `yes`, `no` or `always`. Any other reply is a no,
  and Claude gets your words as the reason. Claude's multiple-choice questions arrive as numbered lists you can
  tap. Long edits come with the whole change attached as a `.diff` file.
- **One progress message per turn.** Claude's steps show in a single message that updates as it works, and it
  doesn't buzz your phone. Replies and questions do.
- **See the subagents.** Subagents Claude starts show in the progress message with what each is doing. `!agents`
  lists them and `!agent N` shows what one reported.
- **Spoken replies.** Send a voice message and the answer comes back as a voice message too, made on your
  computer, as well as in text.
- **Per-chat model and mode.** `!model opus` or `!mode plan` changes one chat without a restart. `!usage`
  shows how much of your Claude limits is used.
- **Messages at set points.** `wrongnumber notify "PR #12 is ready"` posts into a chat from any script, cron job or
  Claude itself. `--wake` also hands the message to Claude, so it can act on it.
- **Carry on anywhere.** Sessions are saved as usual: `claude --resume` opens a chat's session in a terminal, and
  `resume SESSION-ID` in the lobby opens a terminal session as a chat.
- **Light on memory.** Quiet chats are put to sleep after 30 minutes and wake up on your next message, with the
  conversation intact. Past four running chats, the quietest idle one is put to sleep. A busy chat is never stopped.
- **Only you.** The bot obeys one Matrix account, yours, and ignores everyone else.

## Install

You need Claude Code (`claude`) installed and signed in, and a Matrix account for the bot. [docs/SETUP.md](docs/SETUP.md)
shows how to run a small private Matrix server on your own computer, reachable only over Tailscale.

Windows:

```
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/onetrickpony1/wrongnumber/main/install.ps1 | iex"
```

Linux / macOS:

```
curl -LsSf https://raw.githubusercontent.com/onetrickpony1/wrongnumber/main/install.sh | sh
```

Or download `install.cmd` (Windows) or `install.command` (macOS) from the
[latest release](https://github.com/onetrickpony1/wrongnumber/releases/latest) and double-click it. Run the same
line, or the same file, again to update.

The installer includes voice messages. About 500 MB of speech model is downloaded on the first voice message.

## Use

```
wrongnumber setup     # sign the bot in and create the lobby chat
wrongnumber run       # run the bridge; leave it running (docs/SETUP.md has a background service)
```

Accept the lobby invite in your app and send `help`.

In the lobby:

| Command | What it does |
|---|---|
| `new NAME` | opens a new chat; add `in FOLDER` to start in that folder |
| `resume SESSION-ID [NAME]` | opens a chat on an existing session |
| `list` | shows your chats and what each is doing |
| `close NAME` | ends a chat; its session stays on disk |

In a chat:

| Command | What it does |
|---|---|
| `!stop` | interrupts Claude, and answers no to a waiting question |
| `!agents`, `!agent N` | lists subagents, shows what one reported |
| `!model NAME`, `!mode NAME` | switches model or permission mode for this chat |
| `!usage` | shows how much of your Claude limits is used |
| `!restart` | restarts Claude with the conversation intact |
| `!status`, `!close` | shows the folder and session ID, ends the chat |

Everything else goes to Claude.

From scripts:

```
wrongnumber notify "Nightly build finished"                  # into the lobby
wrongnumber notify --chat "site fixes" "CI is green"         # into one chat
gh pr checks 12 --watch && wrongnumber notify --wake "PR #12 checks passed"
wrongnumber send screenshot.png --caption "The new header"   # a file into the chat
```

Inside a chat, Claude already knows about `wrongnumber notify`: ask it to "tell me when the PR is ready" and it
starts a detached watcher that messages you, even if the chat has gone to sleep by then.

## Notes

- **Anyone who controls your Matrix account controls your computer.** Use a strong password, and prefer a private
  server you run yourself.
- wrongnumber doesn't support end-to-end encryption. Chats it opens are unencrypted, and it leaves encrypted rooms
  with a message saying why. On a server that runs on your own computer and is reachable only over Tailscale,
  messages never leave your devices.
- Linux and Windows are supported. macOS should work but is untested.
- More detail: [docs/SETUP.md](docs/SETUP.md), [docs/CONFIGURATION.md](docs/CONFIGURATION.md),
  [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
