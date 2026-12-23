# Configuration

Settings are in `config.toml` in wrong-number's config folder:

- Linux and macOS: `~/.config/wrong-number/`
- Windows: `%APPDATA%\wrong-number\`

`XDG_CONFIG_HOME` moves the Linux and macOS folder as usual. Set `WRONG_NUMBER_HOME` to use another folder.
`wrong-number setup` writes the file. Edit it by hand for the rest, then restart wrong-number. On Windows, put paths
in single quotes (`files_dir = 'C:\Users\you\Files'`): in double quotes a backslash has a special meaning.
[Mistakes in the file](#mistakes-in-the-file) says what happens when something in it isn't right.

A setting or table your version doesn't know is ignored without a message, so check the spelling if one does nothing.
It may also be newer than your version: what isn't in a release yet is listed under "Unreleased" in the
[changelog](../CHANGELOG.md).

| Setting | Default | What it does |
|---|---|---|
| `homeserver` | | Matrix server address |
| `user_id` | | the bot's Matrix ID |
| `access_token`, `device_id` | | the bot's sign-in, written by setup. Keep these secret |
| `owner` | | your Matrix ID. Only messages from it are obeyed |
| `default_cwd` | your home folder | folder new chats start in. `~` is your home folder, here and in the other folder settings |
| `folders` | `{}` | folder shortcuts for `new NAME in SHORTCUT`, like `folders = { site = "~/Apps/site", notes = "~/Documents/notes" }`. Names are matched without regard to case |
| `folder_roots` | `["~/Apps", "~/Projects", "~/src", "~/code"]` | `new NAME in WORD` also looks for a folder called WORD directly inside each of these and inside `default_cwd`. Two folders with that name: you are asked to pick. None, but a close name: you get suggestions and no chat opens. Nothing close: `in WORD` stays part of the chat's name and the chat starts in `default_cwd`, which the lobby says |
| `permission_mode` | `default` | Claude Code permission mode for every chat: `default`, `acceptEdits`, `auto`, `plan`, `dontAsk` or `bypassPermissions` |
| `model` | Claude Code's own default | model for new sessions, such as `opus` or `sonnet` |
| `claude_command` | `claude` | the Claude Code command, or its full path |
| `extra_args` | `[]` | more arguments for every `claude` run, such as `["--add-dir", "/data"]` |
| `idle_minutes` | `30` | quiet chats are stopped after this long. `0` keeps them running |
| `max_running` | `4` | sessions running at once before the quietest idle one is put to sleep. Busy chats are never stopped, so more can run while all are busy |
| `show_tools` | `true` | show Claude's steps and subagents in a progress message. `!steps off` and `!steps on` change it for one chat |
| `show_context` | `true` | end the `✓ Done` line with how full Claude's context is, like `· 42% context`. wrong-number asks Claude Code after each turn, which costs no tokens, and adds the figure a moment after the line appears |
| `show_cost` | `auto` | end the `✓ Done` line with what the turn cost, like `· $0.03`. `auto`: only when Claude Code uses an API key (API billing). On a subscription Claude Code still reports a list-price figure that isn't what you pay, so it is hidden. `always` or `never` decide for you |
| `context_warn_percent` | `80` | when the context gets this full, one quiet note says how full it is and where auto-compact starts, so you can `/compact` at a moment you choose. It comes again only after the context drops back below this (a compaction), also across restarts. `0`: never |
| `compact_note` | `true` | post a quiet note when the conversation is compacted, by `/compact` or by itself, since Claude then works from a summary |
| `question_polls` | `true` | Claude's single-choice questions (AskUserQuestion) also come as a poll; voting answers as tapping a number does. `false`: number reactions and typing only |
| `close_idle_days` | `3` | a chat unused this long (no message from you, no work by Claude) is closed and leaves your chat list like one you closed. Working chats and chats waiting for your answer are never closed. Can be a fraction (`0.5` is 12 hours). `0`: never |
| `close_done_subagents_minutes` | `60` | a subagent chat is closed this long after its subagent finished and its report was posted. `0`: only `!agents close`, `close idle` or closing the main chat close them |
| `close_leave_delay_hours` | `72` | a closed chat (also a subagent chat, a mirror chat, or the old lobby after `clear`) is marked at once as replaced by the lobby, which hides it in Element X, but the bot (and so the auto-join helper) leaves it only this many hours later, so a phone that was asleep still gets the mark. Needed on continuwuity, whose sliding sync never tells Element X about the leave. Can be a fraction. `0`: leave at once, as before (Element X may then keep closed chats listed until "Clear cache") |
| `subagent_chats` | `true` | give each subagent Claude starts its own view-only chat, named after its chat, that shows its task, steps and report without buzzing. `false`: subagents only show in the progress message |
| `voice_model` | `small.en` | speech model for voice messages. `base.en` is faster and smaller, `medium.en` more accurate. The default is pinned to a checked version; other names are downloaded as they are |
| `voice_language` | `en` | language of voice messages. Empty means detect it, but only a multilingual model (`small`, `medium`, `large-v3`) can do that: the default `small.en` and every other `.en` model always transcribe English and ignore this setting |
| `files_dir` | `files` in the config folder | where files you send are saved, in one folder per chat. Folders wrong-number makes can be opened only by you; one that is there already keeps its rights |
| `max_file_mb` | `100` | largest file you can send in, or `wrong-number send` out |
| `files_keep_days` | `30` | files wrong-number saved or made that are older than this are deleted. It keeps a list of them in each folder (`.wrong-number-files`), and nothing else is ever deleted, so `files_dir` may be a folder you use yourself. Files from before there was a list stay when they can't be told apart from yours. Nothing is deleted if `files_dir` holds the settings. `0` turns it off |
| `auto_title` | `model` | a chat opened without a name (`Chat 3`) is renamed once after its first reply. `model`: one tiny request to Claude's Haiku model per new chat (no tools, no saved session, 30 second limit) makes a 2-5 word title from the first message, with the first words of the message as the fallback. `first-words`: only the first words, nothing is sent. `off`: stays `Chat N`. A chat you name or rename yourself is never touched |
| `voice_replies` | `true` | answer voice messages with a voice message as well as text |
| `tts_voice` | `bf_alice` | voice for spoken replies. A [Kokoro voice](https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX/tree/main/voices) name like `bf_alice`, `bm_george` or `af_heart` sounds the most natural. A [Piper voice](https://huggingface.co/rhasspy/piper-voices) name like `en_GB-jenny_dioco-medium` is lighter on memory and quicker |
| `announce_online` | `true` | say in the lobby when wrong-number starts, and when the computer wakes from sleep |
| `follow_account_switch` | `true` | when you sign Claude Code in to another account, move open chats to it (idle ones at once, busy ones after their turn) |
| `archive_closed` | `true` | when you close a chat (`/exit`, `!close`, `close NAME`) or a mirror chat, the bot leaves its room marked as closed. Element X hides it at once (see `close_leave_delay_hours`). With auto-join, the helper leaves it for you when the bot leaves, 72 hours later by default, so it goes from your chat list in every app; without it, you leave it yourself. Only rooms the bot made: a room you made and invited the bot to, or an older one you made, stays for you to leave. `false`: the bot just leaves |
| `chat_pictures` | `true` | give each chat its own picture and Claude the chat's name in it, so "typing" shows which chat it is |
| `screenshots` | `true` | let `!screen` (and `screen` in the lobby) send a screenshot of this computer's screen. `false` turns it off |
| `mirror_sessions` | `true` | give every Claude session started outside wrong-number on this computer a read-only chat (see SETUP.md) |
| `buzz_after_seconds` | `0` | `0`: every reply from Claude buzzes your phone. Above `0`: replies arrive quietly, and a turn that took at least this many seconds ends with one short message that buzzes. Time spent waiting for your answer to a question doesn't count. Questions always buzz (unless muted or in quiet hours). `!buzz done`, `!buzz all` and `!buzz default` change this per chat |
| `terminal_answers` | `false` | let lines typed in `wrong-number open` answer questions and run every chat command, as in 0.1.1. **Turning it on lets any Claude session on the computer answer its own questions** (and turn on `!trust` or `bypassPermissions`) through `wrong-number open`, because they run as you and can reach the same control port. Off, terminal lines still go to Claude as messages and only harmless commands run (the list is in [HOW-IT-WORKS.md](HOW-IT-WORKS.md#terminal-and-phone), Terminal and phone) |

## Resident chats

A resident chat is always open in a fixed folder. It is never closed for being idle, and if it is closed it opens
again within a minute. Add one `[[resident]]` table per chat, at the end of `config.toml`:

```toml
[[resident]]
name = "notes"
folder = "~/Notes"
fresh_daily = "04:00"
```

| Key | What it does |
|---|---|
| `name` | the chat's name. An open chat with this name becomes the resident one |
| `folder` | the folder it runs in. It must exist |
| `fresh_daily` | optional. After this time each day (`"HH:MM"`, the computer's clock) the chat's next message starts a new conversation. A chat that is working or waiting for you is left until it isn't. The old session ID is posted in the chat, so `claude --resume` can still open it. `!fresh` starts one at any time, in any chat |
| `picture` | optional. A PNG (256×256 is best) used as the chat's picture and as Claude's picture in that chat, instead of one from the usual set. Set or change the path, or edit the file, and the chat gets it within a minute. A missing file is logged once and the chat keeps its usual picture |
| `on_reaction` | optional. The program to run when you tap a reaction under a message that a program posted with `--react` (below) |
| `own_posts` | optional, `false`. With `true`, what programs post in this chat (`wrong-number notify`) comes without the heading "Message from a program on your computer", for a chat that belongs to a program. While Claude waits for your answer to a question the heading stays, so a post can't pass for that question |
| `help` | optional. A text file (Markdown) with what this chat is for and what to say in it. `!help` shows it first, before the chat commands. It is read each time, so edits show at once |

A resident chat can have commands of its own, each a word and the program it runs on this computer:

```toml
[resident.commands]
forget = "~/.local/bin/black-box forget"
```

`!forget 10 minutes` in that chat then runs `black-box forget 10 minutes` in the chat's folder and posts what it
prints. Put the table right after its `[[resident]]` table. Claude is stopped first (after the reply under way, if
there is one) and carries on with your next message, so the program may change the conversation's own files. Nothing
goes through a shell. Only messages from your phone run it: not edits, and not lines typed in `wrong-number open`. A
built-in command can't be replaced. The program gets `WRONG_NUMBER_CHAT` (the room), `WRONG_NUMBER_ASKED_AT` (when
you sent it, in seconds since 1970) and `WRONG_NUMBER_FILES` (the folder with the files you sent in the chat), and
15 minutes. When it fails (any exit code but 0) or takes too long, the chat says so below what it printed. It is over
when the program itself ends: something it leaves running in the background goes on and doesn't hold up the chat, but
what that prints later isn't posted. One cut off because wrong-number is stopped isn't run again: the chat says that
it may be half done.

A program can post a message with reactions to tap (`wrong-number notify --react`, see [USAGE.md](USAGE.md)). Your tap
then runs the chat's `on_reaction` program in the chat's folder:

```toml
on_reaction = "~/.local/bin/black-box tapped"
```

It gets three more arguments: `added`, or `removed` when you took your reaction away, the emoji, and the ID of the
message. `WRONG_NUMBER_CHAT` and `WRONG_NUMBER_ASKED_AT` are set as for a command, and it has 5 minutes. What it prints
is posted as a reply to that message, and so is a failure; when it prints nothing, nothing is posted. Claude isn't
stopped for it. Taps are handed over in order, one at a time, and one that was cut off by a restart is handed over
again, so the program must be able to take the same tap twice. Put the line in the `[[resident]]` table itself, above
`[resident.commands]`.

A file that an older setup wrote can have the line `resident = []`, or your resident chats on one `resident = [{...}]`
line. wrong-number takes that together with the tables below it, but other TOML readers, `wrong-number auto-join setup`
among them, refuse such a file: delete the empty line, or run `wrong-number setup` again, which writes tables.

To stop keeping a chat open, take its table out and restart wrong-number. The chat stays open as an ordinary one.

`!model`, `!mode` and `!effort` settings are kept per chat in `state.json`; `!model` and `!mode` win over `model`
and `permission_mode`.
So are `!mute`, `!mute all`, `!buzz` and `!steps`, and the lobby's quiet hours (`quiet 23-08`).

Your normal Claude Code settings still apply on top: permission rules in `~/.claude/settings.json` decide what is
allowed without asking, exactly as in a terminal.

`state.json` in the same folder holds the chats, their session IDs, mirror chats and the local control port, and
`run.lock` shows a running wrong-number. You don't need to edit either. The control token in `state.json` is new
every time wrong-number starts.

## Mistakes in the file

wrong-number checks `config.toml` when it starts. It names the setting and its line, and never shows the value.

**It doesn't start** when it can't tell what you want, or when going on could leave out something you count on:

- the file isn't valid TOML, isn't saved as UTF-8 or can't be opened. The message has the file and, where it can, the
  line
- `homeserver`, `user_id`, `access_token`, `device_id`, `owner`, `default_cwd`, `claude_command` or `extra_args` is of
  the wrong type. `extra_args` can hold limits for Claude, so it is never left out or guessed: it must be a list with
  each word in its own quotes
- `owner` is the bot's own account, since the bot never answers itself

**It starts, with a warning** in the log and in the lobby each time, for any other setting of the wrong type:

- if the value can only mean one thing, that is used: `"45"` is 45, `"false"` is `false`, `false` for a number is `0`,
  one folder for `folder_roots` is a list of one, and `[resident]` is `[[resident]]`
- otherwise the default is used, except where that would delete, close or allow something: then `files_keep_days` and
  `close_idle_days` are `0` (never), and `terminal_answers` and `screenshots` are `false`

It also only warns when the `default_cwd` folder doesn't exist (it may be on a disk that comes later; new chats don't
open there until it does) and when a path has a tab or another control character in it, from a backslash in double
quotes.

Settings it doesn't know are kept and ignored. `wrong-number setup` shows the same warnings and leaves the mistakes in
the file for you to correct; it changes nothing when it can't read the file.

## Environment variables

| Variable | What it does |
|---|---|
| `WRONG_NUMBER_HOME` | the config folder (instead of the default above) |
| `WRONG_NUMBER_CHAT` | set by wrong-number in each chat's Claude process; `notify` and `send` post into that chat by default |
| `WRONG_NUMBER_PASSWORD` | the bot's password for `wrong-number setup`, instead of asking (for scripted setups) |
| `WRONG_NUMBER_SOURCE` | installers only: what to install instead of the release, like a local wheel. Printed when set |
| `WRONG_NUMBER_PYTHON` | installers only: the Python version for wrong-number (default 3.12). Printed when set |
