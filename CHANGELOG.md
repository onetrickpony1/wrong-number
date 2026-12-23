# Changelog

## Unreleased

### Security
- **The auto-join installer can't be shown one server and send your password to another.** A server address in `config.toml`
  that is more than a scheme, a host, a port and a path, or that holds anything but plain characters, is refused, as are
  account names that could change what the screen says. The host is also shown on a line by itself (#81).
- **"Do not ask again for this" is no longer offered for a command with a `*` in it.** Claude Code reads every `*` in
  such a rule as "any text", so one tap on `rm build/*` also allowed `rm build/a.txt -r ../photos`. These commands are
  now asked each time. A rule like `Bash(git add *)`, a plain command with the `*` at its end, is still offered (#82).
- **`!trust` sees through links to your settings.** With `~/.bashrc` or `~/.claude` linked into a dotfiles folder, a
  trusted chat in that folder could change them without a question. Now both the link and the file behind it are
  asked, also for links inside `~/.config` or a project's `.claude` or `.git` folder. A file change with a relative
  path is asked too, since it can't be told which folder it is meant for (#83).
- **Commands run by Claude's Monitor tool and by PowerShell get the same checks as Bash.** `!trust` asks about the
  listed words (`sudo`, `.claude` and so on) and about padded commands in all three, and a prompt shows a padded
  command collapsed and counted, with the whole command as a file. `!trust` also asks about a listed word hidden by a
  line break or by codes, and about encoded text given to a shell (#93).

### Features
- **A chat that speaks for itself.** With `own_posts = true` in its `[[resident]]` table, what programs post in that chat has
  no "Message from a program on your computer" above it, except while Claude waits for your answer. And Claude can end with
  only `[quiet]` when a program has just posted what there is to say, so nothing is said twice.
- **Programs can ask with a tap.** `wrong-number notify --react 👍 --react 👎 "Add it?"` puts those reactions under the
  message, and your tap on one runs the program set as `on_reaction` in the chat's `[[resident]]` table. Taking your
  reaction away runs it too, so a tap can be undone. `wrong-number react POST ✅` changes the reactions later, to show
  how it ended. `--json` gives a program the ID of its message, and `--fallback` the words to use where the reactions
  can't be. `send` takes the same options. Only your own taps count. Without `on_reaction` nothing changes.
- **Spoken replies are easier to follow.** The voice pauses at semicolons, colons and "·", says short days and months in full
  ("Fri 25 Dec" is "Friday 25th of December") and says amounts the way people do ("EUR 43.20" is "43 euros 20").
- **`!help` says what you can just say.** "Start a fresh chat", "restart the chat" and "send me that file" are next to the
  commands they stand for. A resident chat can have a `help` file, which `!help` shows first.
- **`!steps off`** hides the messages with Claude's steps in one chat, until `!steps on`, or for a while: `!steps off
  2h`. Replies, questions and permission prompts still come. Other chats go on as `show_tools` says. It works in mirror
  chats too.
- **Commands of your own in a resident chat.** A `commands` table under `[[resident]]` maps a word to a program:
  `forget = "~/.local/bin/black-box forget"` makes `!forget 10 minutes` run it and post what it prints. Claude is
  stopped first, after any reply under way, and carries on with your next message. Only messages from your phone run
  them, and nothing goes through a shell. `!help` in the chat lists them.
- **`!fresh`** starts a new conversation in a chat, in the same folder, and posts the old session ID so `claude
  --resume` still opens it. If Claude is working or waiting for you, it happens once the reply is done. Asking
  Claude in plain words to start over does the same: it runs the new `wrong-number fresh`, and the new
  conversation starts after its reply. The lobby has no conversation, so it refuses.
- **Ask Claude to restart the chat.** "Restart the chat" or "reload" in plain words makes Claude run the new
  `wrong-number restart`: once its reply is done, Claude starts again with the conversation intact, as with
  `!restart`, so new tools and MCP servers load. When it can't tell a restart from a fresh start, it restarts.
- **Resident chats.** A `[[resident]]` table in `config.toml` keeps a chat always open in a fixed folder. It is never
  closed for being idle, and if it is closed a new one opens within a minute. With `fresh_daily = "HH:MM"` it starts
  a new conversation each day after that time, unless it is working or waiting for you. Made for a chat whose
  memory lives in files, like a notes folder. Without the table nothing changes. `list` in the lobby marks them
  "always open". `picture = "PATH"` gives one its own picture instead of one from the set.
- **`!voice on`** speaks every reply in a chat as a voice message, typed questions included, until `!voice off`.
  `!voice` shows which. It is saved per chat, needs the voice extra and `voice_replies`, and from
  `wrong-number open` it only shows. A voice message can't be sent quietly, so a reply spoken only because of
  `!voice on` is skipped in quiet hours and under `!mute`; `buzz_after_seconds` doesn't hold it back.
- **`wrong-number notify --voice`** also sends the message as a voice message, read like a spoken reply, for a
  morning brief you can listen to. Without the voice extra, or if the voice can't be made, only the text goes and
  the log says so once. In quiet hours and under `!mute` only the text goes.
- **A chat called `Chat N` gets a title** after its first reply, made from your first message, with a quiet note, so
  you can find it later in your chat list and in `find`. By default (`auto_title = "model"`) that costs one tiny
  request to Claude's small Haiku model per new chat, with no tools and no saved session; if it fails or takes
  over 30 seconds the first words of your message are used. `auto_title = "first-words"` sends nothing anywhere,
  `"off"` keeps `Chat N`. It happens once, and never to a chat you named or renamed.
- **`!diff`** shows what changed in the chat's folder: the git status and a per-file summary in the chat, and the
  full diff attached as a file. A folder that isn't under git gets a note.
- **`!retry`** sends your last message to Claude again, so a crash, an error or a mistaken `!stop` doesn't mean
  retyping a long prompt. Voice messages and files go again too.
- **`!get PATH`** sends you a file from the computer, from the chat's folder or by full path. Keys, `.env` files
  and wrong-number's own settings are refused unless you send `!get --force PATH`.
- **Approve with "yes please".** A permission prompt now takes a yes with a few words around it as a yes: `yes
  please`, `ok go ahead`, `yes, do it`, `Yep 👍`, and `Yes please.` in a voice message. Only a short fixed list of
  words counts (please, thanks, go ahead, do it, go for it, ok, sure, yep and a few more); a reply with anything
  else, like `yes but not the lockfile`, or a question mark, like `yes?`, is still a no with your words as the
  reason, and the prompt now says so.
  `this please` works for "don't ask again for this". `always` still has to be written on its own.
- **`!buzz done` in a chat**: Claude's messages there arrive quietly and only the end of each turn buzzes, once,
  with the start of the last reply. Questions waiting for you still buzz, since Claude can't go on without your
  answer. `!buzz all` makes every reply buzz whatever `buzz_after_seconds` says, `!buzz default` goes back to the
  config, and `!buzz` shows how it stands. Saved per chat. Mute and quiet hours still win.
- **A summary when quiet hours end.** One lobby message that buzzes lists what happened in each chat while it was
  quiet: questions still waiting for you (first, with the time), turns finished, errors and chats that closed,
  each open chat linked. Chats on `!mute all` are left out. `quiet off` posts it at once. Nothing comes when nothing happened, and a restart in
  between doesn't lose it.
- **"Yes, and don't ask again for this" on permission prompts.** When Claude Code would offer it in a terminal,
  the prompt gets a 🔁 reaction (or reply `this`) and lists exactly what it allows, such as `Bash(git status:*)`.
  Rules last until the chat restarts or sleeps and are never written to your settings files. It may also offer to
  switch the chat to `acceptEdits` (file edits and file commands such as rm and mv in its folders without asking),
  which stays on after restarts until `!mode default`. Other modes, deny rules, rules for every use of a tool,
  launchers such as `sudo` or `bash`, your whole home folder or above, plans and questions are never offered.
- **Did you mean.** A mistyped command in a chat, like `!stpo`, no longer goes to Claude as a message or counts as the
  answer to a waiting question: the bot answers "Did you mean `!stop`?" and does nothing else. Start a message with `!!`
  and a letter to send it to Claude as `!word`. A typo in the lobby gets a short "Did you mean `new`?" line instead of
  the whole help.
- **Edits are no longer lost without a word.** Editing a command you sent in a chat (`!mdoel opus` to `!model opus`)
  runs the edited command. In the lobby only commands that show things run again, so fixing a typo in `new` doesn't open
  a second chat. Editing anything else gets a quiet note that edits don't reach Claude, so you know to send it again.
- **Folder names in `new`.** `new fix in wrongnumber` finds `~/Apps/wrongnumber` by itself: a bare name is looked
  up in your `folders` shortcuts in config.toml and in the folders inside `~/Apps`, `~/Projects`, `~/src`, `~/code`
  (`folder_roots`) and your default folder, and the lobby says which folder it picked. Two folders with that name,
  or only close names: you get the choices and no chat opens, instead of a chat that quietly works in your home
  folder. A typed path with the wrong letter case (`~/apps/site`) is found too, and iPhone curly quotes around a
  name work like straight ones.
- **`new NAME in FOLDER: MESSAGE`** opens the chat and starts Claude on the message in one step. Without a folder,
  quote the name (`new "form bug": MESSAGE`) or leave it out (`new: MESSAGE`). A colon in a plain name, as in
  `new Bug: login page`, stays part of the name.
- **`recent` in the lobby** lists your last 10 Claude sessions with their title, folder and age, and whether a
  chat is open on one or it still runs on the computer. `resume N` opens one by its number, as a copy when it
  still runs.
- **`!fork NAME` and `!new NAME` in a chat.** `!fork` opens a new chat on a copy of this conversation, so you can
  try another way without losing this one; `!new` opens a fresh chat in the same folder.
- **Unused chats close by themselves.** A chat nobody wrote in, and Claude didn't work in, for 3 days closes and
  leaves your chat list like one you closed (`close_idle_days`, `0` turns it off). Its session stays on disk, so
  `resume SESSION-ID` in the lobby opens it again (the closing note and the lobby list give the ID). A chat that
  is working, waiting for your answer or running background subagents is never closed. Chats from before this
  version go by their session file's age. The lobby lists what closed.
- **Finished subagent chats close by themselves** an hour after their subagent finished and its report was posted
  (`close_done_subagents_minutes`). The report stays in the main chat.
- **Context use and cost on the Done line.** The `✓ Done` line ends with how full Claude's context is, like
  `· 42% context`, and with what the turn cost when you use an API key (`show_cost`: on a subscription Claude Code
  reports a list price you don't pay, so it is hidden). At 80% full one quiet note says where auto-compact starts,
  so you can `/compact` when it suits you; it comes again only after a compaction (`context_warn_percent`). A note
  says when the conversation was compacted (`compact_note`), and `!context` shows what fills the context. Each
  part can be turned off (`show_context`).
- **`close idle` in the lobby** closes, at once, every chat unused for an hour, every finished subagent chat and
  every mirror chat whose session stopped.
- **`!agent N stop`** stops one subagent or background command while Claude's turn carries on; `!stop` in a
  subagent's own chat does the same. It says "Not stopped" if Claude doesn't confirm within 10 seconds. Background
  commands now show in `!agents` too.
- **`!mcp`** shows each MCP server (connector) by name with whether it is connected, pending, failed or needs
  signing in, and `!mcp reconnect NAME` retries one. When Claude starts, a chat names the servers that failed or
  need signing in. Server settings, which can hold tokens, are never shown.
- **Replies tell Claude which message you mean.** Reply to one of Claude's messages, a progress line, a file, a
  diff or one of your own messages, and Claude gets that message quoted with your text (long ones are shortened
  in the middle). It works for voice messages sent as replies too, and for messages from before a restart, which
  are fetched from the server. Messages from anyone else are named but not shown. A reply on the waiting
  question still answers it, and a voice reply to another message no longer does.
- **`!effort low|medium|high|xhigh|max`** sets how hard Claude thinks in one chat, saved like `!model`. Claude
  restarts with it once it is idle and the conversation carries on. `!effort` shows it, `!effort default` resets it.

### Fixes
- **Your own commands and taps start on Windows.** A program written with a normal path (`C:\Tools\box.exe`) lost its
  backslashes and couldn't be started (#74).
- **`--json` works with emoji on Windows.** `notify` and `send` posted the message and then crashed when a program read what
  they print, so it could be posted twice (#119).
- **A "yes" that arrives late no longer approves a question you hadn't seen.** After the computer slept or lost the
  server, a "yes" typed or spoken before a permission question could come in after it and allow the request. Now the
  server's order and times decide: such a message goes to Claude as a message, and the chat says how to answer (#80).
- A `wrong-number notify` into a chat during quiet hours is now in the summary when they end, so a message that
  came silently at night isn't missed.
- A resident chat's own picture that failed to upload is tried again the next minute, instead of never.
- A resident chat's missing picture file is logged once, not every minute.
- A chat taken out of `[[resident]]` gets its usual picture back instead of keeping the resident one.
- The note Claude gets with a picture now says "an image", not "a image".
- On Windows, two saves of the state file at once no longer fail with "access denied": the bridge now saves
  one file at a time.
- `!diff` no longer runs programs from a submodule's own settings when the repo sets `diff.submodule = diff` and a
  submodule moved to a new commit. Submodule changes always show as a short summary.
- `!take` on a session that still runs on the computer no longer opens a second mirror chat for the original once
  your first message starts the copy. It also closes the "Waiting for you on the computer" alert in the new chat.
- `resume SESSION-ID` in the lobby of a session that still runs on the computer now opens a copy, like `!take`,
  instead of two programs writing one session. Its mirror no longer says the session stopped. A second chat on a
  session that already has an open chat is refused, and the lobby names that chat. A session started on the
  computer a few seconds before also counts as running (its transcript changed in the last minute).
- Chat names typed after `new` or `resume` in the lobby are cleaned like other names (control characters out,
  100 characters at most), and a name starting with a dash is refused.
- Lists Claude writes now show as lists: right after a line of text, nested with 2 or 3 spaces, and a numbered
  list straight after a bullet list. A table straight after a list shows as a table, and a code block inside a
  list item (also a nested one) shows as code in that item.
- Only web, mail and Matrix links (`http`, `https`, `mailto`, `matrix`) stay links; any other kind, such as
  `javascript:`, is shown as plain text. A remote image becomes a link instead of being loaded. Only `mxc://`
  pictures stay pictures.
- Long messages split inside `~~~` fences and fences of 4 or more backticks keep the fence, and the next part
  reopens it with its language. A stray ``` in normal text no longer turns the rest into code.
- Spoken replies no longer read out code inside fences of 4 or more backticks or `~~~`.
- Chats, mirror chats and subagent chats in `state.json` keep the settings this version doesn't know, so going back
  and forth between versions loses nothing.
- A setting with a DEL character is saved so `config.toml` still loads.
- Two commands starting at once after the 0.1.0 upgrade can no longer end up with the old settings folder.
- The "install the voice extra" hint now gives the command for this release's wheel on GitHub, not the PyPI name.
- The docs say that `voice_language` only works with a multilingual speech model.
- **Closed chats now leave Element X's chat list without clearing its cache.** On continuwuity, Element X never
  heard that the auto-join helper had left a closed chat for you, so closed chats stayed listed until "Clear
  cache". Now the bot first marks a closed chat as replaced by the lobby, which Element X hides at once, and
  leaves it (so the helper leaves it for you) 72 hours later, so a phone that was asleep still catches the mark
  (`close_leave_delay_hours`, `0` leaves at once as before). This covers chats, subagent chats, mirror chats and
  the old lobby after `clear`, not rooms you made yourself. A message sent in a closed chat before then gets a
  note saying it is closed and how to resume it. Element Web shows such a chat with a "replaced" banner, and a
  mention badge from the server's default rule for the mark, until the leave. Chats that are already stuck in
  Element X need one "Clear cache" (Settings, Advanced). A leave the server keeps refusing is tried less and less
  often and given up on after about three and a half days, instead of a log entry with the full error every
  minute.
  After `clear`, the old lobby (and chats closed meanwhile) is marked only once you have joined the new lobby,
  since Element X kept listing it while the new lobby was only an invite. Leaving an old lobby early no longer
  brings back chats that pointed at it after a "Clear cache".
- Claude in one chat can no longer read other chats' saved files, voice recordings or your screenshots without
  asking. Each chat's Claude may only read its own chat's folder freely, as before for the files you sent there.
  New chats get a folder named after the chat plus a short code, kept when the chat is renamed, so no two chats
  share one. Existing chats keep their folder, except that when two open chats from before shared one (such as
  "a/b" and "a_b"), the first keeps it and the others get their own new folder.
- A file's type and caption can no longer pose as your own words to Claude. A forwarded file keeps the details its
  first sender gave it, so its type is only shown when it looks like a real type, and its caption is quoted and
  marked as possibly someone else's. A type with details such as `audio/ogg; codecs=opus` is shown without them.
- Progress lines show each step's input as code on one line, with hidden and direction-changing characters made
  visible, so a command can no longer show as a harmless step followed by a made-up one. Subagent descriptions
  and types are shown on one line too.
- A short outage of the Matrix server (a restart, a network drop) no longer stops wrong-number and every Claude
  session with it. The bridge keeps trying every 2 to 60 seconds and carries on where it left off; chats keep
  running meanwhile. After an outage of more than a minute the lobby says it is back in touch.
- Messages sent while wrong-number was offline are no longer lost when there were many. A chat with more than the
  sync brings (now 100) has the rest fetched and handled in order, up to 500; if there were even more, the chat
  says that some earlier messages were not seen (mirror and subagent chats aren't told, as they don't read what
  you send). This now also works for the first sync after a restart, which was never checked before. `!stop` and
  answers to questions still go through at once while skipped files download.
- Someone using the bot's token can no longer hide an edit or deletion of a waiting question by reusing one of
  the bridge's transaction IDs: the bridge matches its own events by room and event type too, and never counts a
  deletion as its own.
- A failed or slow `claude auth status` no longer hides a switch of the Claude account: the check is tried again
  (after 10 seconds, then less often up to every 5 minutes while it keeps failing), and a check that hangs is
  stopped after 30 seconds instead of being left running. Mirror chats no longer wait for it.
- The bot no longer joins a room from another server that forged your invite: like the auto-join helper, it only
  takes an invite when every note about the bot in the invite's details is an invite sent by you.
- A mirror chat closed a day after its session stopped now leaves your chat list too. Before, the bot left it
  without the closed mark, so the auto-join helper never took you out and the dead chat stayed listed.
- The auto-join helper no longer runs in a busy loop. On continuwuity, once you had left a closed chat, every
  check for invites came back at once instead of waiting, so the helper asked several times a second, used a
  quarter of a CPU core and kept the homeserver busy too. It now waits for news as it should, never asks more
  than once a second, and pauses for 5 seconds if a server answers at once without moving on. Copy the new
  `joiner.py` to `/usr/local/lib/wrong-number` and restart the helper (see the setup guide).
- The auto-join helper only accepts an invite when every invite to you in it comes from the bot. Another server
  could put a fake "the bot invited you" line in front of its own invite and get you joined to its room.
- Two chats could hang for good when `max_running` put one to sleep just as a message, `/btw` or `notify --wake`
  for it arrived. After that no sleeping chat could start again, idle chats stopped closing, and shutdown hung.
- `max_running` held only when chats started one after another: two sleeping chats woken at once could both start
  without checking it. Each start now sees the others.
- A background subagent of a Claude that stopped (a restart, a crash, `max_running`, an account switch) counted
  as running for ever when it had no subagent chat (`subagent_chats = false`, or past the 20-chat limit), so the
  chat never went to sleep or closed. Every subagent now stops with its Claude, as `!agents` shows.
- A background subagent still running after 50 more subagents had started was dropped from the chat's list, so
  its finish was never announced, its subagent chat never got the report, and the chat could be put to sleep
  while it worked. Running subagents now stay; finished ones make room.
- `wrong-number notify` for a chat that has closed (since chats close after 3 unused days, a watcher started in
  it can easily outlive it) was dropped without a trace. It now goes to the lobby, saying which chat it was for
  and how to open it again (`resume SESSION-ID`). `--wake` doesn't start a closed chat's Claude.
- When Claude crashed but a helper it started kept its output open, a message sent in the next 3 seconds hid the
  crash: no "Claude stopped (exit code N)" note, and its progress message and subagent chats stayed "working".
- The note "That reply is to another message" was posted twice.
- `!agent ²` (or another digit that isn't 0 to 9) gave no answer at all. It now says how to use `!agent N`.
- Editing a lobby `new: MESSAGE` or a `new`, `close` or `resume` in curly quotes no longer opens or closes a chat.
- Editing `!fork`, `!new` or `!screen` in a chat no longer opens another chat or takes another screenshot.
- `!retry` now works after the first message of `new NAME: MESSAGE` failed to reach Claude. A failed poll or
  `notify --wake` no longer offers `!retry`, which would have sent an older message.
- `resume ID` is no longer refused while a `!fork` copy of that session waits for its first message.
- `!fork` keeps the chat's model, effort, mode, buzz, mute and voice settings.
- A forked or resumed chat's Claude may read the files sent earlier in that conversation without asking.
- **The docs and the closing note say when a closed chat leaves your list.** They said "a moment later". Now they
  say Element X hides it at once and the auto-join helper takes it off the list when the bot leaves, after 3 days
  by default (`close_leave_delay_hours`) (#67).
- **The chat help fits a phone, and the docs are complete.** `!help` in a chat is one short line per command,
  grouped, with a link to the new docs/USAGE.md, which has the detail moved out of the README. The
  `terminal_answers` setting points to the full list of commands that work from `wrong-number open`, and
  `wrong-number chats`, `open --name`, `run -v` and the `auto-join` options are documented (#68).
- **A folder typed in the wrong letter case is kept as it is really spelled on macOS and Windows.** `new x in
  ~/apps/site` opened there as typed, so the chat kept `apps/site` for `Apps/Site`. Folders are now shown as
  `~/Apps/site` with forward slashes on Windows too, which `new NAME in ~/Apps/site` takes back as typed.
- **"Don't ask again" drops more forms of your home or a whole drive on Windows and macOS.** A rule like
  `/C:\Users\me/**`, `///c/Users/me/**`, `/users/ME/**` on macOS, a short 8.3 name (`ME~1`), a `:` stream name,
  an admin share (`\\localhost\C$\Users\me`) or a drive with no folder (`C:Users`) could be offered for the
  session. They are dropped now.
- **`!diff` on Windows no longer shows every file as changed.** It skipped git's system settings, where Git for
  Windows keeps `core.autocrlf` and the LFS filter. A git stopped for taking too long on Windows is now reported as
  that, not as "git failed (exit code 1)".
- **Stopping wrong-number right after `new NAME: message` no longer hangs on Python 3.11 and 3.12.** The Claude
  being started for that message is let finish starting (up to 10 seconds) and then stopped with the others. A
  `wrong-number notify --wake` that arrives while wrong-number stops posts its message but starts no Claude.
- **The auto-join helper leaves a closed chat even when the server was down just then.** It asked once and forgot, so the
  chat stayed on your list. Now it tries again until it has left (#84).
- **The auto-join installer leaves no unused sign-in behind.** It makes the helper's system user before signing in, so
  when that fails there is nothing to sign out. `remove` with the server down no longer says the sign-in was signed
  out: it says that it still works and where to remove it (#85).
- **A failed download during an update no longer takes voice messages away.** The installer tries once more, then stops
  and keeps what you have. Without voice messages before, it still installs the rest, and says that running it
  again may add them (#110).
- **The docs say which version they describe.** README, USAGE and CONFIGURATION point to this "Unreleased" part for what
  isn't in a release yet, and the installer links to the guide of the version it installs (#112).
- **How to update and uninstall is written down.** The installers say to restart a wrong-number that is running, and
  SETUP.md has the steps to remove all of it: the auto-join helper, the service, the bot's sign-in and the settings (#122).
- **Another bot account or server gets a lobby that works.** Setup kept the old lobby, which the new bot isn't in, and sent
  the old device's sign-out to the new server. Now it makes a new lobby, says the old chats don't come along, and signs the
  old device out where it was. The same bot at a new address keeps its lobby and chats. Another account of yours gets a new
  lobby too (#32).
- **Adding a `[[resident]]` table to the file setup wrote no longer stops wrong-number.** Setup wrote `resident = []`, and TOML
  allows no table after that. It now writes tables, and files with the old line work too. The same for `[folders]` (#103).
- **`~/Projects` as the default folder works.** The `~` was saved and never replaced, so no chat could open there. Setup also
  asks again when the folder doesn't exist (#104).
- **Setup stops when the server can't be reached**, and says why (connection refused, no such name, not a Matrix server),
  instead of trying for ever. A setup that fails or is stopped leaves the earlier sign-in working (#105).
- **Setup refuses while wrong-number is running**, and says how to stop it and start it again. It used to sign the running
  copy out, which then stayed stopped (#106).
- **A mistake in `config.toml` is named, with its line.** A setting of the wrong type gets a safe value and a warning in the
  log and the lobby, or stops the start when it can't be done without, such as `extra_args`. A file that isn't valid TOML
  gives one plain message, and one saved with a byte order mark is read. One failing step of the minute check no longer
  keeps the others from running (#108).
- **Setup and `run` refuse your own account as the bot's**, since the bot never answers itself (#120).
- **Ctrl+C in setup is one line, not a traceback**, and without input it names the option that was missing (#121).
- **The record of what `!trust` allowed is complete.** Text in a command that looked like the prompt's last line cut
  the record short, and long changes were shortened. Now a long change is posted in full in several quiet messages,
  and past 24,000 characters the whole of it is saved on the computer, with the `!get` that sends it. If the record
  can't be posted, the request is asked instead of allowed. An edit of over 200,000 characters is always asked (#94).
- **Commands and `!fresh` that wait survive a restart.** One of a chat's own commands, or a `!fresh`, sent while Claude
  worked was forgotten when wrong-number restarted before the reply was done. It now runs right after the start, or
  before your next message if that comes first. A command that was cut off while it ran isn't run again: the chat says
  it may be half done. Closing the chat says which commands didn't run. (#72)
- **Replies written while the Matrix server is away reach you later.** They were lost without a word. They are now sent
  once the server is back, in order and once, up to 100 per chat. If wrong-number stops before then, or there were more,
  the chat says how many messages are lost. Questions are still answered no when they can't be shown. (#76)
- **`!stop` also stops a message on its way.** Sent while Claude was being started, or while a file came in, it said
  "Nothing is running." and Claude did the work anyway. It now says "Stopping.", and the message isn't sent, which the
  chat tells you. (#95)
- **A restart says what it cut off.** With `!steps off`, or after a power cut, a reply that was under way just never
  came. The chat now says the reply was cut off, or that your last message hadn't reached Claude, and to send it
  again. Nothing is sent again by itself. (#96)
- **`/btw` forgets with the chat.** After `!fresh`, or after a chat's own command removed something from the
  conversation, a side question still got the earlier side questions and answers to read. It no longer does. (#97)
- **What you send after `!fresh` opens the new conversation.** Sent while Claude was still working, it went to the old
  conversation, which was then forgotten. It now waits for the new one, and the chat says so. Answers to a waiting
  question and commands still go through at once, and `!stop` drops what waits. If Claude stops by itself, what waits
  goes on without you. (#98)
- **`!fresh` in a forked chat ends its access to the other chat's files.** The new conversation could still read the
  files you sent in the chat it was forked from. Resuming the old session ID can read them again, as before. (#99)
- **No stray "OK." after a file.** When a program sent a file and Claude then ended with `[quiet]`, the chat still got
  "OK.". It doesn't any more. A file you get with `!get` meanwhile doesn't count, so the reply is still marked. (#102)
- **A program that fails says so, whatever it printed.** When a chat's own command or the program behind a tap printed
  something and then failed, the chat showed only what it printed, as if it went well. Now the failure and the reason
  follow below it, also when the output is long (#71).
- **A command that leaves something running no longer blocks the chat.** `!sync` whose program starts a helper in the
  background and ends kept the chat waiting for 15 minutes, lost what it printed and stopped the helper. Now the
  output comes as soon as the program itself ends, and the helper goes on. What a program printed before the time limit
  is posted too, and on Windows everything a program started is stopped at that limit, not only the program (#73).
- **A tap cut off by a restart of the service is really handed over again.** The service manager stops the chat's program
  at the same moment as wrong-number. That was taken as a failure: the tap was dropped and the chat got "failed (exit
  code -15)". Now it waits for the next start, as the docs say. A `!command` of your own that is cut off isn't run
  again, and the chat says that it may be half done (#75).
- **A message in the lobby at night is in the morning's summary.** `wrong-number notify` without `--chat`, or for a chat
  that has closed, came silently during quiet hours and nothing told you afterwards. The summary now has a line for the
  lobby, above the chats, and buzzes for it (#78).
- **Fixing the caption of a photo or file no longer sends it to Claude twice.** An edited caption is answered like any other
  edit: "Edits don't reach Claude. Send the fixed text as a new message." (#86).
- **A file with an old, odd name can be sent.** On Linux, `wrong-number send` failed on a name that isn't valid UTF-8 (from
  an old archive or disk), and said only that the connection closed. It is sent now, with a `�` for each part of the
  name that can't be read. When a request can't be handled, `send` and `notify` say why (#117).
- **A file you send keeps its name.** `.gitignore` was saved as `gitignore.txt` and `.env` as `env.bin`: the dot in front is
  kept now, and no ending is made up for a name like that or like `Makefile`. A photo without an ending still gets one.
  A name with half an emoji in it no longer makes the download fail (#118).
- **The clean-up of old files deletes only what wrong-number made.** With `files_dir` set to a folder you use yourself, such as
  `~/Documents`, files of yours whose names start with a date and time were deleted after `files_keep_days`, also in folders
  that belong to no chat. wrong-number now lists what it saves and makes (`.wrong-number-files` in each folder) and deletes
  nothing else. In a `files_dir` of your own, older files stay when it isn't sure that they are its own. It also no longer
  takes away others' access to a folder that was already there (#114).
- **A file from a program no longer buzzes your phone at night.** `wrong-number send` buzzed in quiet hours and in a chat on
  `!mute all`, as Matrix can't send a file quietly. The file waits now: a quiet message says so, a tap on 📥 under it
  brings it at once, and else it comes when quiet hours end or after `!unmute`. The summary counts it. The file of a long
  permission prompt is offered in the same way. `!get`, `!diff` and `!screen` still answer at once (#92).
- **A reply that starts with `>` reaches Claude whole.** Your own lines starting with `>` were taken for the quote older
  apps put before a reply, so they were lost, or the whole message was. Now only a real one, which names who wrote it, is
  taken off (#77).
- **Names, paths and commands no longer show stray backslashes**, in the chat and in notifications: `my_module.py` was
  `my\_module.py` in `!diff`. The `!get --force` hint can be copied as it is, also for a long path, and Claude's questions
  in a poll read as Claude wrote them (#87).
- A table straight after a line of text shows as a table, also inside a list item, instead of as raw pipes and dashes (#88).
- Text cut short inside a code block (a long subagent report, a plan, a subagent chat, a program's output) stays code
  instead of turning into headings and bold text. A code block that is never closed is code to the end, and a question
  with code in it keeps its options apart from the code (#89).
- A code block with a file name or title after its language (such as `python:src/app.py`), or indented by a few spaces, is
  shown as code. The file name or title is shown above it (#90).
- A long question in a script such as Japanese is marked "→ Allowed" or "→ Denied" once you answer it, instead of looking
  open. If a question is ever too long to mark, a quiet reply to it says how it ended (#91).
- The numbers `!agents` shows are always the ones `!agent N` and `!agent N stop` take. With many subagents an app could
  number them itself, so the wrong one could be stopped (#115).
- A long reply in a script such as Chinese keeps its code blocks whole when it is split to fit Matrix: `~~~` and longer
  fences are closed and opened again, and the next part keeps the language (#116).
- **A program no longer stops the answer to your voice message from being read out.** When a `wrong-number notify --wake` came
  while Claude worked on your voice message, the reply came as text only (#100).
- **A chat that starts with a voice message or a file gets a name you know.** It could be called "[Voice message, transcribed
  on this". Now the name comes from what you said, the caption or the file name, and a message from a program no longer
  names the chat (#101).
- **`notify --voice` keeps quiet under `!mute`.** The voice message still came, though only the text should. Under a plain
  `!mute` the text of a notification still buzzes, as before (#109).
- **`notify --voice` says what the chat shows.** When the reactions were refused and the message was changed to its
  `--fallback` words, the voice, and Claude with `--wake`, still got the first words (#111).
- **Spoken replies say prices right.** "$10-$20" is "10 to 20 dollars" and no longer a subtraction, "€5m" is "5 million euros"
  and not metres, and "$3 million" is "3 million dollars" (#79).
- **Code in three backticks on one line no longer silences the rest of a spoken reply** (#107).
- **Spoken replies misread less.** "took 45m" is 45 minutes, "C#" is "C sharp", "Sun's out" isn't about Sunday, "Fri 25/12" is
  "Friday 25th of December", and all indented paragraphs of a list item are read. What can be read in two ways, like
  "in 45m" or "Mon 5/6", is said as it is written (#113).
- **Claude is told when a message had to wait.** In a resident chat, a message that waited behind Claude's turn, or a voice
  message that took a while, has a line in front with the time it came. A program with a hook in that chat can tell a "yes" from
  before its question by it (onetrickpony1/black-box#63).

## 0.3.0 - 2026-11-28

### Features
- **A chat for each subagent.** Each subagent Claude starts gets its own view-only chat, named after its chat
  (`Site fix › 2. Find the auth code`), with the task Claude gave it, its steps as it works, the text it writes,
  its report and how it ended. Subagents of subagents too. Nothing there buzzes. Writes to these chats are
  paced, so a burst of parallel subagents doesn't flood the server. They close with their chat, `!agents close`
  closes the finished ones, and they are kept in `state.json` across restarts. `subagent_chats = false` keeps
  only the progress lines. Mirror chats don't get them.
- **Side questions.** `/btw QUESTION` (or `!btw`) asks Claude a quick question without stopping what it is doing
  or adding to the conversation, as in Claude Code. It works while a turn runs or a permission question waits,
  never answers that question, wakes a sleeping chat, and the answer comes as a reply to your message. In a
  subagent chat it asks the chat's Claude about that subagent. Mirror chats refuse it with a note.
- **Polls.** A poll you post in a chat goes to Claude, and Claude votes in it, with a short reply when it has a
  reason. Claude's single-choice questions also come as a poll, and voting answers them (`question_polls =
  false` turns that off). Both the stable and the unstable (MSC3381) poll events are read.
- **Spoken replies are easier to follow.** Each line, list item and heading is now read as a sentence of its own
  with a pause after it, and a longer pause after each paragraph. Before, a list ran on as one breathless
  sentence. Symbols, units, times and paths are said in words ("8.4 GB" is "8.4 gigabytes", "→" is "to",
  `~/.config` is "home slash config"), emoji are dropped, and small tables are read row by row.
- **A more natural voice.** Spoken replies use the Kokoro voice `bf_alice` by default (a 92 MB download on first
  use). It is clearer and less flat than the old Piper voice. Set `tts_voice = "en_GB-jenny_dioco-medium"` to keep
  the old voice, which now also reads a little slower. On Python 3.14, where Kokoro doesn't install yet, the
  Piper voice is used.

### Fixes
- Polls, stickers, locations and other things the bridge can't read no longer look undelivered: they get a read
  receipt, and the ones Claude can't see get a short note saying so.

## 0.2.0 - 2026-11-28

### Features
- **Chats are easy to tell apart.** Each chat gets its own picture, one of 30 animals handed out in a shuffled
  order so open chats don't share one, and Claude takes the chat's name inside it, so "typing" shows the chat's
  name instead of the bot's. Renaming a chat renames Claude in it too. Chats from before get theirs on the next
  start. `chat_pictures = false` turns this off.
- **Trust a chat for a while.** `!trust 30m` (up to 2 hours, `!trust` alone is 10 minutes) lets permission prompts
  in that chat through by themselves. Each one is still posted quietly, marked "→ Allowed (trusted until 14:32)",
  so there is a record. Plans, Claude's questions, prompts with a ⚠ warning (such as running outside the
  sandbox), file changes outside the chat's folder or to settings, start-up files and installed code (`~/.claude`,
  `~/.config`, every hidden file directly in your home folder, `~/.local/lib`, `~/.local/share/uv`, `~/bin`,
  wrong-number's own code, on Windows `AppData\Roaming`, `AppData\Local\Programs` and the PowerShell profiles, a
  `.claude`, `.git`, `.vscode` or `.idea` folder or `.envrc` anywhere), every file
  change when the chat works in your home folder or `/`, and Bash commands that mention wrong-number, `.claude`,
  sudo and the like are still asked. Other commands, web fetches and MCP tools are let through, and a command can
  change anything you can. Trust ends by itself with a note, with `!trust off`, when the chat closes or when
  wrong-number restarts, and `!status` shows how long it has left.
- **Screenshots from your phone.** `!screen` in a chat, or `screen` in the lobby, sends a screenshot of the
  computer's screen, and `!screen window` the active window. It uses spectacle, grim, gnome-screenshot, scrot or
  import on Linux, `screencapture` on macOS and PowerShell on Windows. Screenshots are cleaned up with the other
  files. `screenshots = false` turns it off.
- **Search all your chats.** `find TEXT` in the lobby searches what you and Claude said in every chat (closed ones
  too) and mirror chat, and shows the newest 10 matches with the chat, the time and the words around each.
- **`/exit` closes a chat**, as in Claude Code (`/quit` and `/close` too). When you close a chat yourself, the
  bot leaves its room marked as closed: with auto-join the chat leaves your list a moment later; without it, you
  leave it yourself. Only rooms the bot made go by themselves: a room you made and invited the bot to stays for
  you to leave. `archive_closed = false` leaves no mark.
- **New chats without an invite to accept (Linux).** `wrong-number auto-join setup` prints the steps to install
  a small helper that accepts the bot's invites to you: copy it and its installer into a root-owned folder, check
  their SHA-256 sums against the release notes, and run that copy with the system's Python. Nothing from your home
  folder, where Claude sessions could change it, runs as root or sees your password. The helper runs as its own
  system user from root-owned code, and its sign-in for your account is readable by that user only, so Claude
  sessions can't use it, as long as they can't become root. It also leaves the chats the bot closed for you, a
  moment after closing, so they go from your list; only rooms the bot made, so older rooms and rooms you made stay
  for you to leave. Before asking for your password, the root step shows the server it goes to for you to confirm
  (or takes it with `--server`, which `--password-stdin` needs), since a Claude session could change
  `config.toml`. It never sends messages. The setup guide now also says plainly that the recommended Matrix server runs as your
  own user, so a Claude session could read its database or change its settings; run it as its own system user
  for full separation.
- **The lobby is called Lobby** and has its own picture, a front-desk bell, so it isn't mistaken for a chat.
- **`clear` empties the lobby.** It makes a new, empty Lobby room and moves you to it, and the bot leaves the old
  one: with auto-join it leaves your list too, otherwise you leave it yourself. Deleting messages one by one would
  have left a "message deleted" line for each. Open chats stay open. If the new lobby can't be saved, the old one
  stays.
- **Mirror chats tell you when a session waits for you.** When a Claude session on the computer stops at a
  permission prompt or a question, its mirror chat gets one message that buzzes, once per wait, and it is marked
  when the wait is over. With Remote Control on, it links to the session in the Claude app (`!link` shows it any
  time), so you can answer from your phone; with it off, the chat says so and offers `!take`.
- **You decide what buzzes.** `!mute` in a chat stops Claude's replies buzzing your phone while questions still
  do, `!mute all` silences the chat, and `!unmute` undoes it. `quiet 23-08` in the lobby keeps every chat quiet
  during those hours, questions included. `buzz_after_seconds` makes only long turns buzz, once, when they end.
- **`status` in the lobby** shows every chat and mirror chat in one message: what each is doing, the current
  step and how long the turn has run, model, mode, and whether it is muted, with quiet hours at the top.

### Fixes
- **A question changed after it was asked is answered no.** The bot's token is in `config.toml`, which Claude
  sessions can read, so a session could edit the waiting question to look harmless, or delete it, and have your
  yes answer the real request. Now an edit or deletion the bridge didn't make answers it no, marks it and says so
  in the chat. That also holds for a change that arrives before the question is fully up (an attached diff
  edited while the prompt is still being sent), and the check is made again when your answer comes in. When the
  sync skips events in a chat, so a change could have been missed, a waiting question there is answered no too.
  A message, reaction or other post made with the bot's token under a waiting question makes a typed answer ask
  it again at the bottom first.
- **Lines typed in `wrong-number open` no longer count as you.** Any Claude session on the computer could type
  into a chat that way and answer its own permission prompts (`always`), or send `!trust`, `!mode
  bypassPermissions` or `/exit`. Now a terminal line never answers a question (it goes to Claude as a message,
  with a note), and only harmless commands run from there: `!stop`, `!status`, `!help`, `!agents`, `!agent`,
  `!usage`, and `!trust off`. `terminal_answers = true` brings back the old way, at that risk.
- **Closing a mirror chat keeps it closed.** Before, closing the chat of a session that was still running opened
  a new one 10 seconds later. The session is remembered until it hasn't run for a day, and the time it was last
  seen is saved every 10 minutes while it runs.
- **`wrong-number open` needs a real folder.** The control port opened a chat in any folder it was sent; now the
  folder must exist and can't be `/`.
- **The auto-join installer is careful with what it touches as root.** It reads `config.toml` only if it is a
  plain file owned by you (not a link) of a sensible size, writes the helper's sign-in file without following
  links, signs the previous sign-in out even when a later step fails, and only on the same server.
- **Chats you invite the bot to get their picture at once**, instead of on the next restart.
- **Two waits in a row each get their "waiting for you" alert**, also when Claude Code doesn't say when the wait
  started.
- **`buzz_after_seconds` doesn't count time spent waiting for your answer**, so a quick turn that waited on a
  question no longer buzzes as a long one.
- **`find` keeps to its 20 seconds** on transcripts with very long lines.
- **A hand-edited `state.json` with a word where a number goes** no longer stops wrong-number starting.
- **Mirror chats have the session's own name**, the one you gave it with `/rename` (or else the title Claude gave
  it), instead of the made-up name in Claude's session list, and they follow a later `/rename`.
- **Mirror chats no longer post the summary Claude writes when a long session is shortened.** It showed up as
  a long message from "You, on the computer".

## 0.1.1 - 2026-11-28

### Features
- **Renamed to wrong-number**, to match the naming of the other tools: the command is `wrong-number`, the
  settings folder `~/.config/wrong-number` (`%APPDATA%\wrong-number` on Windows) and the variables `WRONG_NUMBER_*`.
  Old settings move over on first start, the old `WRONGNUMBER_*` variables still work, and `wrongnumber` stays as
  a second name for the command. The installers remove the old copy. If you run it as a service, rename the
  service file and change its command (see SETUP.md).
- **Terminal and phone together.** `wrong-number open` starts a chat in the current folder that you can type into
  from the terminal and from your phone at once. `--chat NAME` joins an open chat.
- **Mirror chats for your other sessions.** Claude sessions you start on the computer yourself (in a terminal,
  with Remote Control or in the background) each get a read-only "🖥" chat that follows what they say and do.
  `!take` carries one on as a normal chat, as a copy while the original still runs.
- **Follows your Claude account.** When Claude Code is signed in to another account, open chats move to it: idle
  ones at once, busy ones after their turn, each with a note. Signing out is reported in the lobby.
- **Answered questions are marked.** A question now shows → Allowed, → Denied, or that it is no longer waiting.

### Fixes
- **A "yes" only answers the question you saw.** Before, a message written before a question appeared (queued
  behind a download or a transcription), or a reply to any other message, could approve whatever was waiting.
  Now only messages that arrive after the question count, and a reply counts only on the question itself.
- **Spoken answers must be a plain "yes" or "no".** Before, a misheard "Okay." approved a request, and "always"
  could be said. Now anything else is a no, and "always" needs typing.
- **Prompts show what really runs.** Before, Claude's description could fake a prompt and push the real command
  off screen, long commands and huge edits were cut without the rest attached, settings such as running outside
  the sandbox or replacing every occurrence weren't shown, and hidden characters passed through. All are shown
  or attached now, and diff lines no longer run together.
- **Approving a plan never turns on "always".**
- **Messages from `wrong-number notify` are marked** as coming from a program on your computer, so one can't pass
  for a question.
- **Forwarded file names can't pose as your words** in what Claude is told about a file.
- **Other people in a room.** Before, anyone invited to a chat's room saw everything in it. Now the chat closes
  and the bot leaves, and it won't use a room with someone else in it. Two chats can't share a name.
- **The local control port is safer.** Its token is new on every start, clients check that the bridge really runs
  before sending it, it never goes through an HTTP proxy, and idle connections are dropped.
- **Saved files are private.** Diffs, long replies and spoken replies were readable by other users of the
  computer; now files and folders are yours only. `wrong-number send` opens a file once and checks it as opened.
- **Background subagents are no longer stopped as idle**, and a chat moving to a new account waits for them.
- **A full disk no longer turns an approved plan into no** or leaves `!close` half done.
- **`!stop` is no longer lost** while a chat is starting, and messages queued before it are dropped, with a note.
- **A stuck Claude process can't freeze a chat.** A line over 64 MB, or a helper holding its output open, used to
  hang the chat, `!restart` and even shutdown.
- **Nothing is handled twice after a crash**, and messages still arriving at shutdown are handled.
- **The progress message keeps up** with steps that come in while it is being updated, and is posted anew when
  it grows too big to edit.
- **`wrong-number notify` reports a slow bridge** instead of printing a traceback.
- **Voice messages sent while Claude is working** no longer leave the chat looking busy for ever.
- **Installers install the release**, not the newest unreleased code, and install without voice messages where
  those can't be installed (Windows on ARM). Overrides are printed, and `UV_INSTALL_DIR` is honoured.
- **Speech models are pinned** to checked versions.
- **`wrong-number setup`** signs out the device from the last setup, and refuses plain `http://` except for this
  computer. The service no longer restarts in a loop after the bot is signed out.
- **SETUP.md**: the download step now works as written (the file name was wrong), with a stable version, a
  checksum, the `well_known` setting Element X needs, and advice on Tailscale access and passwords.

## 0.1.0 - 2026-11-27

### Features
- **First version.** One Matrix chat per Claude Code session, opened from a lobby chat or a direct chat with the
  bot. Permission prompts and multiple-choice questions are answered in the chat. `wrong-number notify` posts into a
  chat from scripts, and `--wake` hands the message to Claude too. Quiet chats sleep and wake with their
  conversation intact.
- **Photos, files and voice messages.** Photos reach Claude as images and other files as saved paths. English
  voice messages are transcribed on your computer (the `voice` extra) and can answer questions. `wrong-number send`
  posts a file into a chat.
- **Answer by tapping.** Questions come with 👍 and 👎, or number, reactions to tap.
- **One quiet progress message per turn**, edited in place, with each subagent's task, steps and status.
  `!agents` and `!agent N` list subagents and show their reports.
- **Spoken replies** to voice messages, made on your computer with Piper.
- **`!model`, `!mode` and `!usage`.** Switch model or permission mode per chat without a restart, and see how much
  of your Claude limits is used.
- **Long edits come with a `.diff` file.**
- **Old files are cleaned up.** Files wrong-number saved or made are deleted after 30 days (`files_keep_days`).
- **Online notices.** The lobby says when wrong-number starts and when the computer wakes from sleep.
