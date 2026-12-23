# Setting up wrong-number

wrong-number needs three things:

1. a Matrix server with two accounts: yours and the bot's
2. a Matrix app on your phone (Element works well)
3. `wrong-number run` running on the computer where Claude Code is installed

Any Matrix server works. The steps below run a small private one on the same computer, reachable only from your
own devices over Tailscale. Nothing goes through anyone else's server.

## 1. A private Matrix server (Linux)

[continuwuity](https://continuwuity.org) is a light Matrix server in a single file.

Download a stable release (not an `-alpha` or `-rc` one) from its
[releases page](https://forgejo.ellis.link/continuwuation/continuwuity/releases), check it, and make it private
and executable. For version 26.9.4 on a 64-bit Intel or AMD computer:

```
mkdir -p ~/.local/share/continuwuity && cd ~/.local/share/continuwuity
curl -LO https://forgejo.ellis.link/continuwuation/continuwuity/releases/download/v26.9.4/conduwuit-linux-static-amd64
echo "06d27e760351a2396080168af1457206fe0da0ec902bbd9484d2617267f220a2  conduwuit-linux-static-amd64" | sha256sum -c
mv conduwuit-linux-static-amd64 conduwuit && chmod 700 conduwuit
mkdir -m 700 -p data ~/.config/continuwuity
```

The project doesn't publish checksums; the one above is of the file as downloaded when this guide was written.
For another version, compare it with a second download from another network, or build it yourself.

Save this as `~/.config/continuwuity/continuwuity.toml` (then `chmod 600` it). Replace the server name with your
computer's Tailscale name (`tailscale status --self` shows it), and pick a long random registration token:

```toml
[global]
server_name = "your-pc.your-tailnet.ts.net"
database_path = "/home/YOU/.local/share/continuwuity/data"
address = ["127.0.0.1"]
port = 6167
allow_federation = false
allow_registration = true
registration_token = "CHANGE-ME-long-random-text"

[global.well_known]
# Element X signs in through this address. Without it, it tries port 443 and fails.
client = "https://your-pc.your-tailnet.ts.net:8448"
```

Run it as a user service. Save as `~/.config/systemd/user/continuwuity.service`:

```ini
[Unit]
Description=continuwuity Matrix server

[Service]
Environment=CONDUWUIT_CONFIG=%h/.config/continuwuity/continuwuity.toml
ExecStart=%h/.local/share/continuwuity/conduwuit
Restart=on-failure

[Install]
WantedBy=default.target
```

```
systemctl --user daemon-reload
systemctl --user enable --now continuwuity
loginctl enable-linger "$USER"      # keeps it running when you are logged out
```

Make it reachable from your tailnet, with HTTPS (phones need it):

```
tailscale serve --bg --https=8448 http://127.0.0.1:6167
```

**The server runs as your own user, and so do Claude sessions.** A session could read the server's database in
`data` or change its settings, binary or service file, and through that reach your account (read your chats,
post as you, answer Claude's questions). Keep `data` at mode 700 as above, which keeps out other users but not
you. For full separation, run the server as its own system user instead, as the auto-join helper below does: a
system service with `User=`, its files owned by that user and not readable by yours. This guide keeps the simpler
setup.

The server address for apps is now `https://your-pc.your-tailnet.ts.net:8448`. Every device on your tailnet can
reach it, including devices of other people you share the tailnet with. If you do, limit port 8448 to your own
devices with a [Tailscale access rule](https://tailscale.com/kb/1018/acls), because past Tailscale the only lock
is the Matrix password. Matrix has no second sign-in step, so give both accounts long random passwords.

## 2. The two accounts

In Element on your phone, choose "Sign up", edit the server to `https://your-pc.your-tailnet.ts.net:8448`, and
register your own account with the registration token. The first account on a continuwuity server is its admin.

Create the bot account the same way, in a private browser window (app.element.io) so you stay signed in on your
phone. Don't create it with the admin room's `create-user` command: the password would stay in that room's
history on the server and on every device you use.

Then turn registration off: set `allow_registration = false` in the config and run
`systemctl --user restart continuwuity`.

## 3. wrong-number

Install it (see the README), then:

```
wrong-number setup
```

It asks for the server address, the bot's ID (`@claude:your-pc.your-tailnet.ts.net`), your ID, the folder new
chats start in (it must exist; `~/Projects` is fine), and the bot's password. The password is used once to sign in
and is not stored. Accept the lobby invite in Element.

An answer that can't be right is asked again. If setup can't reach the server, or you stop it with Ctrl+C, it says so
in a line or two and nothing is saved. Each answer can also be given as an option (`--homeserver`, `--bot`, `--owner`,
`--folder`), and the password in the environment variable `WRONG_NUMBER_PASSWORD`.

Try it in the foreground first:

```
wrong-number run
```

If something goes wrong, `wrong-number run -v` (`--verbose`) logs every step.

Send `help` in the lobby, then `new test`, and say hello in the new chat.

Open new chats with `new NAME` in the lobby. Element turns on encryption for direct chats you start from the app,
and wrong-number can't read encrypted rooms, so it leaves them with a message saying so.

### Running setup again

Run `wrong-number setup` again when the server signed the bot out, or to change the server, an account or the default
folder. The other settings stay as they are.

1. Stop wrong-number first (`systemctl --user stop wrong-number`, or Ctrl+C in its terminal). Setup signs the bot in
   again and its old sign-in out, which would cut off a running wrong-number and the chats at work, so it refuses
   while one runs.
2. Run `wrong-number setup`. Press Enter to keep an answer. The old sign-in keeps working until the new one, and a new
   lobby if one is needed, are there and saved.
3. Start it again (`systemctl --user start wrong-number`).

The lobby and the chats stay when it is the same bot account, also when its server has a new address. With another bot
account, a server that was set up anew, or another account of yours, setup makes a new lobby and the old chats don't
come along: they stay in your app, but nothing answers there any more. Their conversations are still on the computer,
so `recent` in the new lobby lists the last ones to `resume`. If you use auto-join, set that up again too.

### Run it in the background (Linux)

Save as `~/.config/systemd/user/wrong-number.service`:

```ini
[Unit]
Description=wrong-number
After=network-online.target continuwuity.service

[Service]
ExecStart=%h/.local/bin/wrong-number run
Restart=on-failure
RestartSec=10
# Exit code 3: the server signed the bot out. Restarting won't help: run wrong-number setup, then start it again.
RestartPreventExitStatus=3

[Install]
WantedBy=default.target
```

```
systemctl --user daemon-reload
systemctl --user enable --now wrong-number
journalctl --user -u wrong-number -f      # the log
```

After exit code 3 the service stays stopped, also once setup is done: `systemctl --user start wrong-number` starts it.
With a mistake in `config.toml` that stops the start (see [CONFIGURATION.md](CONFIGURATION.md#mistakes-in-the-file)),
the service tries again every 10 seconds, so it comes up by itself once you correct the file.

So it also starts after a reboot before you log in, run `loginctl enable-linger "$USER"` once.

If `claude` isn't found from the service, set `claude_command` to its full path (`command -v claude`) in the
config file.

### Run it in the background (Windows)

Use Task Scheduler: a task that runs `wrong-number run` "At log on", with "Restart if the task fails" turned on.

## Join new chats without accepting an invite (Linux, optional)

Matrix never puts you in a room without your say, so each new chat arrives as an invite to accept. To skip
that, a small helper can accept the bot's invites for you:

```sh
wrong-number auto-join setup     # prints the steps to run; it does nothing as root itself
wrong-number auto-join status
wrong-number auto-join remove    # prints the step that signs the helper out and deletes it
```

`wrong-number auto-join setup --config PATH` points the printed steps at another `config.toml` than yours.
`--password-stdin` makes the root step read your Matrix password from standard input instead of asking for it,
for scripts; you then type your server's address into the printed step yourself (see below).

Run these as yourself, without sudo. `setup` prints four commands for you to run:

```sh
sudo install -d -m 755 -o root -g root /usr/local/lib/wrong-number
sudo install -m 644 -o root -g root .../wrong_number/joiner.py .../wrong_number/joiner_setup.py /usr/local/lib/wrong-number/
sha256sum /usr/local/lib/wrong-number/joiner.py /usr/local/lib/wrong-number/joiner_setup.py
sudo /usr/bin/python3 -I /usr/local/lib/wrong-number/joiner_setup.py setup --config ~/.config/wrong-number/config.toml
```

The first two copy the helper (`joiner.py`) and its installer (`joiner_setup.py`) into a folder only root can
change. The third shows their SHA-256 sums: compare them with the release notes of the version you installed
before the last step. `setup` prints the sums too, but that printout comes from your home folder, where a Claude
session could have changed wrong-number, so the release notes are what counts. Both files are short and use only
Python's standard library, so you can also read the copies before running them. The last step runs the checked,
root-owned installer with the system's Python in isolated mode (`-I`, which loads nothing from your folders). It
refuses to run from anywhere else. It reads `config.toml` only if it is a plain file (not a link) owned by
you. It then shows the server address your password will go to, with its host by itself below it, and asks you to
type yes: `config.toml` is yours, so a Claude session could have changed the address to one that collects your
password, so check it is your own server. An address or account name that could read on the screen as another one is
refused: one with a user name in it (`https://NAME@HOST`), a `?` or `#` part, spaces, or other than plain characters.
(With `--password-stdin`, give the address yourself with `--server URL`; it must match `config.toml`.) Then it asks
for your Matrix password once, signs the helper in, and sets up its user and service. The helper's previous sign-in,
if any, is signed out, also when a later step fails, but only on the same server. Have the Matrix server running when
you remove the helper: only the server can end its sign-in. If that fails, the last line says so, and you remove
"wrong-number auto-join" in your app's sessions list yourself. Running `setup` again after an update prints the same
steps, which replace the files.

**Why not just `sudo wrong-number auto-join setup`?** wrong-number is installed in your home folder, which Claude
sessions can change. Run as root, a changed copy would get root and your password. Earlier versions worked that
way; now running it with sudo is refused.

**One thing this doesn't cover: your terminal.** Your shell reads start-up files a session could have changed
(trust always asks about those, but a session you allowed could still do it), for example to put its own `sudo`
in front of the real one. If that worries you, run the four commands from a text console (Ctrl+Alt+F3) logged in
as root, with the paths written out.

The helper needs a sign-in for your own account, and anything holding that could post as you, including answering
Claude's questions. So it is kept away from your user account, and from every Claude session, which runs as you:

- it runs as its own system user, `wrong-number-joiner`, and its sign-in is in `/var/lib/wrong-number-joiner`,
  readable by that user only;
- its code is a root-owned copy in `/usr/local/lib/wrong-number`, run by the system's Python, so your account
  can't change what runs with the key, and the step that runs as root is a checked, root-owned copy too;
- it only joins rooms the bot invited you to, and leaves for you the chats the bot closed, right after the bot
  leaves them marked as closed. Element X hides a closed chat at once; the bot leaves it `close_leave_delay_hours`
  later (72 by default), and then it goes from your chat list in every app. It only leaves rooms the bot made:
  rooms you made and invited the bot to, and older rooms from before this version that you made, stay for you to
  leave. It asks the server for nothing but invites, membership changes and, for a closed chat, who made the room,
  and it never sends a message.

The copy in `/usr/local/lib/wrong-number` doesn't update with wrong-number: after an update, `wrong-number
auto-join status` says when it differs, and running the `setup` steps again replaces it. To keep the helper's
sign-in, run only the first three steps (copy and check), then `sudo systemctl restart wrong-number-joiner.service`.

**This only helps if Claude can't become root.** If your account can use `sudo` without a password (a
`NOPASSWD` rule), any Claude session can read the key through root, and you're better off without auto-join.
Check with `sudo -n -l`. **It also only helps if the Matrix server is out of Claude's reach.** The server set up
above runs as your own user, so a session could read its database or change its settings and reach your account
that way, helper or not (see section 1). For full separation, run the server as its own system user too. The
helper shows up in Element's sessions list as "wrong-number auto-join".

## Update

Run the install line from the README again. That replaces the files, but a wrong-number that is running goes on with the
old version, so restart it, best when no chat is working. Chats carry on with your next message.

- Linux service: `systemctl --user restart wrong-number`.
- Windows: files in use can't be replaced, so end the task in Task Scheduler first, run the install line, then run the
  task again.
- In a terminal: stop it with Ctrl+C and start `wrong-number run` again.

If you use the auto-join helper, `wrong-number auto-join status` then says whether its copy needs updating too.

If voice messages can't be downloaded, the installer stops rather than take away the ones you have: run it again later.

## Uninstall

`uv tool uninstall wrong-number` removes only the program. The background service, the auto-join helper with a sign-in
for your own account, the bot's sign-in and your settings all stay. To remove everything, go in this order, with the
Matrix server still running:

1. **The auto-join helper** (Linux, if you set it up). Run `wrong-number auto-join remove`, then the step it prints.
   This needs the program, so do it before you remove that. The last line says whether the helper's sign-in was signed
   out.
2. **The background service.** On Linux:

   ```
   systemctl --user disable --now wrong-number
   rm ~/.config/systemd/user/wrong-number.service
   systemctl --user daemon-reload
   ```

   On Windows, end the task in Task Scheduler and delete it. If wrong-number runs in a terminal, stop it with Ctrl+C.
3. **The bot's sign-in.** Its token is in `config.toml` and works until the server ends it. Sign in as the bot in a
   private browser window (app.element.io), sign out the session called "wrong-number" in the sessions list in the
   settings, then sign out there too.
4. **The program:** `uv tool uninstall wrong-number`.
5. **The settings folder:** delete `~/.config/wrong-number`, or `%APPDATA%\wrong-number` on Windows. It holds the
   settings, the list of chats and the files you sent. If you set `files_dir`, those files are in that folder instead.

What is left is not only wrong-number's: uv, the speech models in `~/.cache/huggingface`, and the conversations, which
Claude Code keeps in `~/.claude`. The rooms stay in your chat app until you leave them.

## Sessions you start on the computer

Every Claude Code session running on the computer (in a terminal, with Remote Control, or in the background) gets
a chat of its own named "🖥 NAME", which shows what it says and does. Messages typed there can't reach a session
wrong-number didn't start: send `!take` to carry the conversation on in that chat instead (a copy, while the
original still runs). To work on one chat from the terminal and the phone at once, start it with
`wrong-number open` (see [USAGE.md](USAGE.md)). Turn mirror chats off with `mirror_sessions = false`.

## When the computer is asleep

The Matrix server runs on the same computer, so while it is asleep your phone can't reach anything. Wake it from
your phone with a Wake-on-LAN app, for example [TailWake](https://github.com/onetrickpony1/tailwake) running on a
device that stays on. When wrong-number notices the computer has woken, it says so in the lobby, so you know when
to start typing.

## Phone notifications

Your phone buzzes for Claude's replies, questions and problems. Progress messages are sent as notices and updated
by editing, and neither notifies under Matrix's default push rules. To hide progress altogether, turn off
`show_tools` (see [CONFIGURATION.md](CONFIGURATION.md)).
