# How it works

```
phone app  <->  Matrix server  <->  wrongnumber run  <->  claude -p (one per chat)
                                         ^
                       wrongnumber notify (local control port)
```

## Chats and sessions

The bot is a single Matrix account. Each chat is a direct-message room with its own name, so your app lists each
session separately. The lobby is one more room, created by `wrongnumber setup`.

Each chat runs `claude -p --input-format stream-json --output-format stream-json` in the chat's folder, with
`--session-id` the first time and `--resume` after that. The process stays alive between messages, so a chat
behaves like an open terminal session. Messages sent while Claude is working are queued and handled in order.

Claude's text replies are sent as normal messages, which notify your phone. Each turn's steps (`→ Bash: git
status`) go into one progress message, a notice that is edited in place at most every 2 seconds and ends with
`✓ Done in 42 s, 5 steps`. Notices and edits don't notify under Matrix's default push rules, so your phone buzzes
for replies, questions and problems, not for progress. When Claude writes text partway through a turn, later
steps start a new progress message below it, so the chat reads in order. If a turn ends with no text, a short
`✓ Done.` message is sent so you still hear about it.

## Subagents

When Claude starts a subagent (the Agent tool), the progress message shows it with its type, task, tool count,
time and current step, and a tick when it finishes. The CLI reports subagent steps with a `parent_tool_use_id`,
and their start and end as `task_started` and `task_notification` events. `!agents` lists the chat's subagents,
and `!agent N` shows the report one sent back, with the path of its full log. Long reports come as a file.

## Model, mode and usage

`!model` and `!mode` send `set_model` and `set_permission_mode` control requests, so a running session switches
without a restart. Both are saved per chat and used when the chat starts again. `!usage` shows the latest
`rate_limit_event` the CLI sent (the 5-hour and weekly limits).

## Permissions

Questions come with ready-made reactions: 👍 and 👎 on permission prompts, and number reactions on
multiple-choice questions. Tapping one answers, as does typing. For an edit too long to read in the prompt, the
whole change is attached as a `.diff` file just before it. A Write prompt says whether it replaces an existing
file and how big it is, but never shows that file's current contents: those would reach the chat before you had
approved anything.

wrongnumber starts Claude with `--permission-prompt-tool stdio`, so anything Claude Code would ask about in a
terminal comes to wrongnumber as a `can_use_tool` request. wrongnumber sends the question to the chat and waits for
your reply. Your permission rules in Claude Code's settings still decide what needs asking in the first place.

`always` answers yes to every later request in that chat until it is restarted or goes to sleep. It never
approves a plan (ExitPlanMode): that is always asked.

While a question is waiting, `!stop` answers it with no and interrupts Claude, and the other `!` commands still
work. If Claude withdraws a question, your next message goes to Claude as normal. Replies to a question that quote
it (a "reply" in your app) are read without the quote.

Questions from Claude's AskUserQuestion tool go through the same route and come back as its answers.

## Sleeping chats

A chat that has been quiet for `idle_minutes` has its `claude` process stopped. The session is on disk, so your
next message starts it again with `--resume` and the conversation carries on. Each running session uses a few
hundred megabytes of memory, which is why `max_running` exists. Stopping a process also stops Claude's own
background tasks, so Claude is told to start long watchers as detached processes.

## Reliability

- Each Matrix event is handled in its own task. A failure is logged and never stops the bridge, and each room's
  messages are still handled in order.
- Long messages are split to stay under Matrix's event size limit. If a question can't be delivered, the request
  is answered no, so Claude never waits on a prompt you can't see.
- If the server stops accepting the bot's sign-in, `wrongnumber run` exits and asks you to run `setup` again.
- A second `wrongnumber run` on the same computer refuses to start.

## Encryption

wrongnumber doesn't read end-to-end encrypted messages. Chats it opens are unencrypted. If you invite it to an
encrypted room, or turn encryption on in a chat, it says why and leaves.

## Photos, files and voice

Files you send are downloaded into `files/<chat name>/` in the config folder (see `files_dir`). Then:

- **Photos** (JPEG, PNG, GIF, WebP up to 3.5 MB) go to Claude as images, with the saved path and your caption.
  Bigger images go as a path, and Claude opens them with its Read tool.
- **Other files** go to Claude as a note with the saved path, name, size and type.
- **Audio files** that aren't voice messages (an mp3 you attach) go to Claude as files, not transcribed.
- **Voice messages** (recorded in the app) are transcribed with faster-whisper on this computer. The text is posted back to you
  (`🎤 ...`) and sent to Claude. If a question is waiting, the transcript answers it, so you can say "yes".
  The speech model loads on the first voice message and unloads after 10 quiet minutes.
- **Spoken replies.** When a turn was started by a voice message, its reply is also read out with Piper
  (`tts_voice`) and sent back as a voice message. Code blocks and links are left out of the spoken version.

A download starts as soon as the file arrives and gives up after 10 minutes. Claude gets it in the chat's
turn, so a photo and the text you type after it reach Claude in that order. `!stop` and answers to a waiting
question never wait behind a download.
Saved names include part of the message ID, so two files with the same name never overwrite each other. Files
that wrongnumber saved or made and that are older than `files_keep_days` are deleted once an hour. Files you or
Claude put there under other names are left alone.

`wrongnumber send` refuses wrongnumber's own settings files (they hold the bot's sign-in) and anything over
`max_file_mb`.

`wrongnumber send FILE` uploads a file and posts it into the chat: images, audio and video as their own message
types, so they show inline, and anything else as a file.

## Notifications

`wrongnumber run` listens on a random port on 127.0.0.1, protected by a random token stored in the private
`state.json`. `wrongnumber notify` reads both and posts the message. Sessions get the variable `WRONGNUMBER_CHAT` set
to their own room, so `wrongnumber notify` run by Claude goes into its own chat by default. With `--wake`, the text
is also sent to Claude as a message starting with `[notification]`.

## Code map

- `cli.py`: the commands
- `core.py`: the bridge logic (lobby, chat commands, permissions, sleeping, notifications). It doesn't know about
  Matrix
- `matrix.py`: the Matrix side, built on matrix-nio
- `session.py`: one `claude` process and its stream-json protocol
- `render.py`: message text, splitting, and reading your replies
- `activity.py`: the progress message and subagent tracking
- `voice.py`: speech to text for voice messages
- `speech.py`: spoken replies
- `control.py`: the local control port
- `config.py`: settings and state files
