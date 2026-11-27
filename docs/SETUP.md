# Setting up wrongnumber

wrongnumber needs three things:

1. a Matrix server with two accounts: yours and the bot's
2. a Matrix app on your phone (Element works well)
3. `wrongnumber run` running on the computer where Claude Code is installed

Any Matrix server works. The steps below run a small private one on the same computer, reachable only from your
own devices over Tailscale. Nothing goes through anyone else's server.

## 1. A private Matrix server (Linux)

[continuwuity](https://continuwuity.org) is a light Matrix server in a single file.

Download the `conduwuit-linux-static-amd64` file from its
[releases page](https://forgejo.ellis.link/continuwuation/continuwuity/releases) into
`~/.local/share/continuwuity/`, make it executable, and save this as `~/.config/continuwuity/continuwuity.toml`.
Replace the server name with your computer's Tailscale name (`tailscale status --self` shows it), and pick a
long random registration token:

```toml
[global]
server_name = "your-pc.your-tailnet.ts.net"
database_path = "/home/YOU/.local/share/continuwuity/data"
address = ["127.0.0.1"]
port = 6167
allow_federation = false
allow_registration = true
registration_token = "CHANGE-ME-long-random-text"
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

The server address for apps is now `https://your-pc.your-tailnet.ts.net:8448`. Only devices on your tailnet can
reach it.

## 2. The two accounts

In Element on your phone, choose "Sign up", edit the server to `https://your-pc.your-tailnet.ts.net:8448`, and
register your own account with the registration token. The first account on a continuwuity server is its admin.

Create the bot account the same way (for example in a private browser window), or send this in the server's admin
room, which continuwuity opens for you:

```
!admin users create-user claude A-LONG-PASSWORD
```

Then turn registration off: set `allow_registration = false` in the config and run
`systemctl --user restart continuwuity`.

## 3. wrongnumber

Install it (see the README), then:

```
wrongnumber setup
```

It asks for the server address, the bot's ID (`@claude:your-pc.your-tailnet.ts.net`), your ID, the folder new
chats start in, and the bot's password. The password is used once to sign in and is not stored. Accept the lobby
invite in Element.

Try it in the foreground first:

```
wrongnumber run
```

Send `help` in the lobby, then `new test`, and say hello in the new chat.

Open new chats with `new NAME` in the lobby. Element turns on encryption for direct chats you start from the app,
and wrongnumber can't read encrypted rooms, so it leaves them with a message saying so.

### Run it in the background (Linux)

Save as `~/.config/systemd/user/wrongnumber.service`:

```ini
[Unit]
Description=wrongnumber
After=network-online.target continuwuity.service

[Service]
ExecStart=%h/.local/bin/wrongnumber run
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

```
systemctl --user daemon-reload
systemctl --user enable --now wrongnumber
journalctl --user -u wrongnumber -f      # the log
```

So it also starts after a reboot before you log in, run `loginctl enable-linger "$USER"` once.

If `claude` isn't found from the service, set `claude_command` to its full path (`command -v claude`) in the
config file.

### Run it in the background (Windows)

Use Task Scheduler: a task that runs `wrongnumber run` "At log on", with "Restart if the task fails" turned on.

## When the computer is asleep

The Matrix server runs on the same computer, so while it is asleep your phone can't reach anything. Wake it from
your phone with a Wake-on-LAN app, for example [TailWake](https://github.com/onetrickpony1/tailwake) running on a
device that stays on. When wrongnumber notices the computer has woken, it says so in the lobby, so you know when
to start typing.

## Phone notifications

Your phone buzzes for Claude's replies, questions and problems. Progress messages are sent as notices and updated
by editing, and neither notifies under Matrix's default push rules. To hide progress altogether, turn off
`show_tools` (see [CONFIGURATION.md](CONFIGURATION.md)).
