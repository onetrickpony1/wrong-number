# Changelog

## Unreleased

### Features
- **First version.** One Matrix chat per Claude Code session, opened from a lobby chat or a direct chat with the
  bot. Permission prompts and multiple-choice questions are answered in the chat. `wrongnumber notify` posts into a
  chat from scripts, and `--wake` hands the message to Claude too. Quiet chats sleep and wake with their
  conversation intact.
- **Photos, files and voice messages.** Photos reach Claude as images and other files as saved paths. English
  voice messages are transcribed on your computer (the `voice` extra) and can answer questions. `wrongnumber send`
  posts a file into a chat.
- **Answer by tapping.** Questions come with 👍 and 👎, or number, reactions to tap.
- **One quiet progress message per turn**, edited in place, with each subagent's task, steps and status.
  `!agents` and `!agent N` list subagents and show their reports.
- **Spoken replies** to voice messages, made on your computer with Piper.
- **`!model`, `!mode` and `!usage`.** Switch model or permission mode per chat without a restart, and see how much
  of your Claude limits is used.
- **Long edits come with a `.diff` file.**
- **Old files are cleaned up.** Files wrongnumber saved or made are deleted after 30 days (`files_keep_days`).
- **Background subagents** show as running until they report, not as finished when they start.
- **Online notices.** The lobby says when wrongnumber starts and when the computer wakes from sleep.
