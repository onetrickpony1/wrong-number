# Configuration

Settings are in `config.toml` in wrongnumber's config folder:

- Linux and macOS: `~/.config/wrongnumber/`
- Windows: `%APPDATA%\wrongnumber\`

Set `WRONGNUMBER_HOME` to use another folder. `wrongnumber setup` writes the file. Edit it by hand for the rest, then
restart wrongnumber.

| Setting | Default | What it does |
|---|---|---|
| `homeserver` | | Matrix server address |
| `user_id` | | the bot's Matrix ID |
| `access_token`, `device_id` | | the bot's sign-in, written by setup. Keep these secret |
| `owner` | | your Matrix ID. Only messages from it are obeyed |
| `default_cwd` | your home folder | folder new chats start in |
| `permission_mode` | `default` | Claude Code permission mode for every chat: `default`, `acceptEdits`, `auto`, `plan`, `dontAsk` or `bypassPermissions` |
| `model` | Claude Code's own default | model for new sessions, such as `opus` or `sonnet` |
| `claude_command` | `claude` | the Claude Code command, or its full path |
| `extra_args` | `[]` | more arguments for every `claude` run, such as `["--add-dir", "/data"]` |
| `idle_minutes` | `30` | quiet chats are stopped after this long. `0` keeps them running |
| `max_running` | `4` | sessions running at once before the quietest idle one is put to sleep. Busy chats are never stopped, so more can run while all are busy |
| `show_tools` | `true` | show Claude's steps and subagents in a progress message |
| `voice_model` | `small.en` | speech model for voice messages. `base.en` is faster and smaller, `medium.en` more accurate |
| `voice_language` | `en` | language of voice messages. Empty means detect it |
| `files_dir` | `files` in the config folder | where files you send are saved, in one folder per chat |
| `max_file_mb` | `100` | largest file you can send in, or `wrongnumber send` out |
| `files_keep_days` | `30` | files wrongnumber saved or made (names starting with a date and time) older than this are deleted, in the chat folders and `outgoing` only. Other files are never touched, and nothing is pruned if `files_dir` holds the settings. `0` turns it off |
| `voice_replies` | `true` | answer voice messages with a voice message as well as text |
| `tts_voice` | `en_GB-jenny_dioco-medium` | voice for spoken replies, any [Piper voice](https://huggingface.co/rhasspy/piper-voices) name, like `en_US-lessac-medium` |
| `announce_online` | `true` | say in the lobby when wrongnumber starts, and when the computer wakes from sleep |

`!model` and `!mode` settings are kept per chat in `state.json`, and win over `model` and `permission_mode`.

Your normal Claude Code settings still apply on top: permission rules in `~/.claude/settings.json` decide what is
allowed without asking, exactly as in a terminal.

`state.json` in the same folder holds the chats, their session IDs and the local control port. You don't need to
edit it.
