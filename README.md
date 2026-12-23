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

This page and the [docs](docs) describe the newest code, which can be ahead of the release that the installer
installs. What isn't in a release yet is listed under "Unreleased" in the [changelog](CHANGELOG.md). For the docs of
the version you have, pick its tag (`wrong-number --version` shows which) in the branch menu on GitHub.

## Features

- **One chat per session.** Each Claude Code session is its own conversation in your chat list. Open one from
  the lobby (`new NAME in FOLDER`), or invite the bot to a new unencrypted room.
- **Full Claude Code.** Every chat runs the real `claude` command on your computer, with your CLAUDE.md files,
  memory, MCP servers, skills and permission rules, exactly as a terminal session.
- **Permission prompts in the chat.** Tap 👍 or 👎, or reply `yes`, `no`, `always` or `this` ("don't ask again
  for this"). Claude's questions come as numbered lists or polls. `!trust 30m` lets one chat's prompts through
  for a while, still asking about risky ones.
- **Photos, files and voice.** Send a photo, a file or a voice message (transcribed on your computer). Claude
  sends files back, and answers a voice message with one, made on your computer too.
- **Reply to point at something.** Reply to any message and Claude gets it quoted with your words.
- **You decide what buzzes.** Progress updates quietly in one message per turn. `!mute`, `!buzz done` and
  `quiet 23-08` cut the rest down, and when quiet hours end one message sums up what happened.
- **Watch each subagent.** Each subagent Claude starts gets its own view-only chat. `!agents` lists them and
  `!agent N stop` stops one while the rest carry on.
- **Per-chat settings.** `!model`, `!mode` and `!effort` change one chat without a restart. The `✓ Done` line
  shows how full the context is, and with an API key what the turn cost.
- **Carry on anywhere.** `claude --resume` opens a chat's session in a terminal, `resume` in the lobby opens a
  terminal session as a chat, and `wrong-number open` lets you type into one chat from both at once.
- **See your other sessions.** Claude sessions you start on the computer each get a read-only chat that buzzes
  you when they stop at a question. `!take` carries one on in the chat.
- **Messages from scripts.** `wrong-number notify "PR #12 is ready"` posts into a chat from any script, cron job
  or Claude itself, and `--wake` hands it to Claude to act on. In a resident chat it can carry reactions to tap, and
  your tap runs a program.
- **No invites to accept (Linux, optional).** An auto-join helper, running as its own system user, accepts the
  bot's invites for you and takes closed chats off your list. See [SETUP.md](docs/SETUP.md).
- **Tidy by itself.** Each chat gets its own animal picture. By default, quiet chats sleep after 30 minutes
  (`idle_minutes`), past four running chats the quietest idle one sleeps (`max_running`), and chats unused for 3
  days close. A busy chat is never stopped.
- **Chats that are always open.** A `[[resident]]` table in `config.toml` keeps a chat open in a folder you choose,
  such as a notes folder. It never closes for being idle, and it can start a fresh conversation each day.
- **Follows your Claude account.** Sign Claude Code in to another account and open chats move to it, each when
  it is idle.
- **Only you.** The bot obeys one Matrix account, yours. If anyone else joins a chat's room, the chat is closed.

## Install

You need Claude Code (`claude`) installed and signed in, and a Matrix account for the bot.
[docs/SETUP.md](docs/SETUP.md) shows how to run a small private Matrix server on your own computer, reachable only over
Tailscale.

Windows:

```
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.ps1 | iex"
```

Linux / macOS:

```
curl -LsSf https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.sh | sh
```

Or download `install.cmd` (Windows) or `install.command` (macOS) from the
[latest release](https://github.com/onetrickpony1/wrong-number/releases/latest) and double-click it.

Run the same line, or the same file, again to update. A wrong-number that is running goes on with the old version until
you restart it: `systemctl --user restart wrong-number` for the background service on Linux. SETUP.md has more on
[updating](docs/SETUP.md#update) and on [uninstalling](docs/SETUP.md#uninstall), which takes more than removing the
program.

The installer includes voice messages. About 500 MB of speech model is downloaded on the first voice message.

## Use

```
wrong-number setup     # sign the bot in and create the lobby chat
wrong-number run       # run the bridge; leave it running (docs/SETUP.md has a background service)
```

Accept the lobby invite in your app and send `help`. In the lobby, `new site fixes in ~/Apps/site` opens a chat
(a bare folder name such as `site` works too) and `recent` lists your last 10 Claude sessions to `resume`. In a
chat, everything you write goes to Claude. `!help` lists the chat commands, and `!close` ends the chat and keeps
its session on disk.

In a terminal on the computer:

```
wrong-number open                      # a new chat for this folder, used here and on your phone at once
wrong-number open ~/Apps/site --name site   # a chat for another folder, with its own name
wrong-number open --chat NAME          # join an open chat from the terminal
wrong-number chats                     # list open chats
```

From scripts:

```
wrong-number notify --chat "site fixes" "CI is green"
wrong-number send screenshot.png --caption "The new header"
wrong-number fresh --chat "site fixes"
wrong-number restart --chat "site fixes"
```

[docs/USAGE.md](docs/USAGE.md) lists every command, in the lobby, in a chat and on the computer.

## Notes

- **Anyone who controls your Matrix account controls your computer.** Use a strong password, and prefer a private
  server you run yourself.
- wrong-number doesn't support end-to-end encryption. Chats it opens are unencrypted, and it leaves encrypted rooms
  with a message saying why. On a server that runs on your own computer and is reachable only over Tailscale,
  messages never leave your devices.
- Linux and Windows are supported. macOS is tested in CI but not used day to day.
- Answers to a question count only when they arrive after it, so a "yes" you wrote to something else never approves
  a request.
- Closed chats: Element X hides them at once. The bot leaves 72 hours later (`close_leave_delay_hours`), and the
  auto-join helper then takes them off your chat list in every app; without it, leave them yourself.
- More detail: [docs/USAGE.md](docs/USAGE.md), [docs/SETUP.md](docs/SETUP.md),
  [docs/CONFIGURATION.md](docs/CONFIGURATION.md), [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). The chat pictures are drawn from Noto Color Emoji (SIL Open Font
License 1.1) by `scripts/make_pictures.py`.
