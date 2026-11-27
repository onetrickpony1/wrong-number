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
