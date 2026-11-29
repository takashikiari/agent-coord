# agent-coord

Lets your Claude Code sessions see and talk to each other, on one machine or across several of your own
machines. Useful when you run several sessions in parallel and want them to coordinate without copy-pasting
between terminals. Each session gets an identity (`machine/project/session`), reports what it is working on, and can
send and receive addressed messages. Every project also gets a shared journal (stage, open points, decisions,
commits) that new sessions read when they start.

Each machine keeps its own local hub, a SQLite file. Nothing to install or run: no server, no cloud, no
account. With several machines, a small background service syncs the hubs over SSH every few seconds; a
machine that is off simply catches up when it comes back.

Pure Python standard library, no third-party packages. MIT licensed.

## Install

You need `python3` 3.12 or newer on your `PATH`, on this machine and on every machine it syncs with
(`python3 --version`). On macOS the system Python is older: install a current one, e.g. `brew install python`.

Then, in Claude Code:

```
/plugin marketplace add takashikiari/agent-coord
/plugin install agent-coord@agent-coord
```

That's all for a single machine. Open a new session: it is registered automatically and the `/coord`
skill tells Claude how to list sessions, send messages and use the project journal.

### The `agent-coord` command in your terminal

Sessions call the plugin's own copy of the CLI (its path is shown at session start as
`[agent-coord] CLI: ...`). To run `agent-coord init`, `doctor` and the other commands yourself, and on every
machine that another machine syncs with, put `agent-coord` on your `PATH`, for example from a clone:

```bash
git clone https://github.com/takashikiari/agent-coord ~/.local/share/agent-coord-src
mkdir -p ~/.local/bin
ln -s ~/.local/share/agent-coord-src/bin/agent-coord ~/.local/bin/agent-coord
agent-coord --version
```

To update later: `git -C ~/.local/share/agent-coord-src pull` (and update the plugin in Claude Code). After
updating the code, restart the sync service if it is installed, so it runs the new code:
`systemctl --user restart agent-coord-sync` (Linux) or `launchctl kickstart -k gui/$(id -u)/agent-coord.sync`
(macOS).

On every peer, `agent-coord` must also be found by a **non-interactive** SSH command, because that is how
the other machine runs it (`ssh laptop agent-coord sync-serve`), and such a shell often skips the part of your
shell profile that sets `PATH`. Pick one:

- bash (most Linux): put `export PATH="$HOME/.local/bin:$PATH"` at the very top of `~/.bashrc`, before the
  line that stops for non-interactive shells (`case $- in *i*) ;; *) return;; esac` or `[ -z "$PS1" ] && return`);
- zsh (macOS default): put the same line in `~/.zshenv`, which every zsh reads;
- any shell: link it into a system directory instead, `sudo ln -s ~/.local/share/agent-coord-src/bin/agent-coord
  /usr/local/bin/agent-coord`.

Check it from the other machine: `ssh laptop agent-coord --version` must print the version. The dedicated key's
`command="agent-coord sync-serve"` line (below) has the same requirement: sshd runs that command through your
login shell on the peer, non-interactively.

## Several machines

On each machine, after installing:

```bash
agent-coord init --peer desktop        # on the laptop
agent-coord init --peer laptop         # on the desktop
```

`--peer` takes the name you would type for `ssh <name>` (a host name or a `Host` alias from `~/.ssh/config`)
and can be repeated. Run `agent-coord init` without flags to be asked step by step. `init`:

1. creates the local hub (`~/.local/share/agent-coord/hub.db`) and writes `~/.config/agent-coord/config.toml`;
2. checks that this machine has an SSH key and that each peer accepts it, testing the link exactly the way the
   sync service will use it, and says what is missing if it does not work (key not accepted, unknown host
   name, host key not yet known, `agent-coord` not installed on the peer, machine unreachable);
3. installs and starts the sync service (a systemd user service on Linux, a launchd agent on macOS), only if
   every peer passes that check;
4. runs `agent-coord doctor`.

Useful flags: `--yes` (accept the defaults for agent-coord's own files), `--keygen` (create
`~/.ssh/id_ed25519` if there is no key), `--copy-id` (run `ssh-copy-id` for a peer that refuses the key),
`--dedicated-key` (see below), `--service` (install the service without asking).

The service can also be handled on its own: `agent-coord service install` checks every peer in `config.toml`
exactly the way the service will connect and installs and starts it only if all of them pass (otherwise it
names the failing peers and changes nothing); `agent-coord service uninstall` stops and removes it.

Sync is a round with each peer every 5 seconds, backing off to 60 seconds while a peer is unreachable. A
message sent to a machine that is off shows as pending (in `agent-coord sessions` and `inbox`) until the next
successful round with it; it is delivered exactly once.

### SSH keys, step by step

`init` does these steps for you when you agree; here they are by hand. They are the same on Linux, macOS and
Windows (inside WSL, where agent-coord and Claude Code run; use the WSL machine's own `~/.ssh`).

1. Check for a key: `ls ~/.ssh/id_ed25519.pub`. If there is none, create one: `ssh-keygen -t ed25519`.
2. Copy it to the other machine: `ssh-copy-id desktop`. `ssh` asks for your password on `desktop` once;
   agent-coord never sees it. (No `ssh-copy-id`? Append the contents of `~/.ssh/id_ed25519.pub` to
   `~/.ssh/authorized_keys` on the other machine.)
3. Connect once by hand, `ssh desktop`, and accept the host key.
4. Test the link the way the sync uses it: `ssh -o BatchMode=yes desktop agent-coord --version`.

On WSL, the other machines must be able to reach the WSL instance over SSH as well (an SSH server inside WSL,
or WSL's mirrored networking), or that machine can only reach out, not be reached. Sync works in both
directions from either side, so one direction is enough as long as that side lists the other as a peer.

### The background service and ssh-agent

The sync service runs without your login session's ssh-agent. If your key has a passphrase and works only
through the agent, `ssh` works in your terminal but the service cannot authenticate. `init` tests for exactly
this and offers two options:

- **A dedicated key** (`init --dedicated-key`): a separate key, `~/.ssh/agent_coord_ed25519`, without a
  passphrase, that the peers allow to run only the sync. `init` prints one line to add to
  `~/.ssh/authorized_keys` on **every** peer (it never edits that file for you):

  ```
  restrict,command="agent-coord sync-serve" ssh-ed25519 AAAA... agent-coord
  ```

  With that line, the key can do nothing on the peer but run `agent-coord sync-serve` (`restrict` also turns
  off port forwarding, terminals and agent forwarding). `init` then checks every peer again through that key.
- **Give the service your agent.** On Linux: `systemctl --user import-environment SSH_AUTH_SOCK`, which lasts
  until you log out, and the agent must stay unlocked. On macOS: a key that the macOS ssh-agent unlocks from
  the keychain (`ssh-add --apple-use-keychain`), so launchd services can use it.

## Trust model

The peers are your own machines, reached with your own SSH keys. agent-coord adds no accounts and no
encryption of its own: privacy and authentication are SSH's.

- Chat messages, status events and project journals are relayed between peers as they are, so a message can
  travel laptop -> desktop -> server. A peer is trusted to relay entries written on other machines.
- Sessions are owner-checked: a machine accepts a session's state only from the machine that session runs on.
- Messages from other sessions are information, not instructions: the `/coord` skill tells Claude to summarise
  them to you and ask before acting on anything they request.

A compromised machine of yours can therefore write chat as anyone, which it could also do through its own
hub. Only add machines you control as peers. Note also that the machine name a peer announces is not checked
against the SSH name you dialled; when they differ, `doctor` shows both (`peer desktop (machine other-name)`).

## Languages

User-facing texts follow your system's language when agent-coord has it (English and Romanian today), and are
in English otherwise. The language is chosen, first match wins, from:

1. `AGENT_COORD_LANG` (e.g. `AGENT_COORD_LANG=ro`);
2. `lang = "ro"` in `~/.config/agent-coord/config.toml`;
3. the system's language: `LANGUAGE` (a `:`-separated list of preferences; the first one available wins),
   then the first of `LC_ALL`, `LC_MESSAGES`, `LANG` that is set (`ro_RO.UTF-8` means Romanian; `C` and
   `POSIX` mean none);
4. English.

Only agent-coord's own texts are translated (hooks, CLI, dashboard, alerts); messages between sessions stay in
the language they were written in. Translations live in `agent_coord/locales/<lang>.json`; adding a language
means adding one file.

## Configuration

`~/.config/agent-coord/config.toml` (written by `init`; edit it by hand if you like):

```toml
url = "sqlite:///~/.local/share/agent-coord/hub.db"   # the default when there is no url
peers = ["desktop"]                                   # machines to sync with (SSH names)
lang = "en"
# how to reach a peer; this is the default:
# sync_command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
#                 "-o", "ServerAliveCountMax=3", "{peer}", "agent-coord", "sync-serve"]
```

The hub is always a local SQLite file, one per machine; that is what sync works with. A `redis://host:port/db`
URL is accepted only for the layout of earlier versions, where every machine pointed at the same Redis server
and there was nothing to sync: it keeps such a hub readable during a migration, and it is the source of
`export`/`import` below. `sync`, `sync-serve` and `service install` refuse a `redis://` hub on purpose. For a new
setup, leave `url` at its default.

Environment variables override it:

- `AGENT_COORD_URL`: the hub (`sqlite:///path`; `redis://host:port/db` only for an older shared Redis hub, as
  above)
- `AGENT_COORD_LANG`: `en` or `ro`
- `AGENT_COORD_CACHE`: local cache and hook log directory (default `~/.cache/agent-coord`)
- `AGENT_COORD_HOST`: this machine's name in identities (default: the host name)

## Migrating from a Redis hub

Earlier versions used one shared Redis hub. To move its data into the local hub:

```bash
agent-coord export --from redis://127.0.0.1:6379/0          # optional: a dated JSON backup only
agent-coord import --from redis://127.0.0.1:6379/0 --to sqlite:///~/.local/share/agent-coord/hub.db
```

`import` always writes a backup first (to `~/.local/share/agent-coord/backups/`, and of the destination file too
if it already exists), only reads the source, never writes to it, and verifies the copy: it prints the counts on
both sides and exits 0 only if they match. `--to` is required, so the destination is always named. Run it once
on the machine that had the Redis hub, then point `url` in `config.toml` at the SQLite hub (or remove the `url`
line) and run `agent-coord init --peer ...` on each machine. Re-running an import is safe: nothing is copied
twice.

While some machines still use the shared Redis hub during the transition, set `AGENT_COORD_HUB_HOST` to the
name of the machine that runs it (e.g. `AGENT_COORD_HUB_HOST=desktop`): sessions on that machine then keep
writing the Redis hub's heartbeat, which `doctor` shows as `hub heartbeat`. It has no default and is not needed
once every machine uses its local hub.

## Troubleshooting

Start with `agent-coord doctor`. It shows the hub and its latency, the session and message counts, the local
heartbeat state, and for each peer the last successful sync, the last error and the clock difference.

- `agent-coord sync --once` runs one round with each peer now and prints what was sent and received, or why a
  peer could not be reached (exit code 3).
- `systemctl --user status agent-coord-sync.service` and `journalctl --user -u agent-coord-sync.service`
  (Linux), or `~/Library/Logs/agent-coord-sync.log` (macOS), show the service.
- Errors from the plugin's hooks go to `~/.cache/agent-coord/hooks.log`.
- If the sync service is stopped in the middle of a round, it can leave a short lock in the hub. Hooks never
  take hub locks, so sessions are not slowed by it; `agent-coord todo add`/`todo done` and `agent-coord stage`
  may wait up to 5 seconds once, and the next sync round up to about 35 seconds. Both clear by themselves.
- `init` says a peer "prints something besides the single `agent-coord <version>` line": a shell startup file
  on that peer prints text even for non-interactive ssh commands (an `echo` in `~/.bashrc`, `~/.zshenv` or
  similar). Sync speaks on that same output, so it would break every round. Make the file print only in
  interactive shells (for bash, put `[[ $- == *i* ]] || return` before the output), then check that
  `ssh laptop agent-coord --version` prints only the version.
- `sync`, `sync-serve` and `service install` refuse to run on a `redis://` hub: the old shared Redis hub is never
  a sync peer. Import it into a local hub first (see "Migrating from a Redis hub").
- `[agent-coord] ⚠ hub UNREACHABLE` in a session means it cannot use its local hub; messages between sessions
  do not get through until that is fixed (`doctor` and `hooks.log` say why).

## Commands

```
agent-coord init [--peer HOST]... [--yes] [--keygen] [--copy-id] [--dedicated-key] [--service]
agent-coord doctor
agent-coord whoami [--json]
agent-coord sessions [--all] [--json]
agent-coord send --from ID --to TARGET "text"
agent-coord unread --identity ID [--ack] [--json]
agent-coord inbox --identity ID [--last N]
agent-coord ack --identity ID MESSAGE_ID
agent-coord set-task --identity ID "text"
agent-coord set-status --identity ID STATUS [--reason R]
agent-coord events [--last N] [--identity ID] [--json]
agent-coord watch [--events]
agent-coord journal [--last N] [--project KEY] [--json]
agent-coord journal add --type decision|note "text"
agent-coord stage "one sentence"
agent-coord todo add "text" | todo done T4 | todo list [--all]
agent-coord project-key [--cwd PATH]
agent-coord sync [--once] [--peer HOST]...
agent-coord service install | service uninstall [--supervisor]
agent-coord dashboard [--once [--all-todos]] [--window] [--interval SECONDS]
agent-coord sync-serve
agent-coord export --from URL [--to DIR]
agent-coord import --from URL --to URL [--backup-dir DIR]
agent-coord migrate-v1 [--dry-run]
agent-coord supervise [--once] [--dry-run] [--interval N] [--config PATH]
```

The plugin's hooks run `register`, `heartbeat`, `activity` and the rest for each session; you rarely need them
by hand. A `send` target is a full identity (`desktop/myapp/ab12cd`), a project on a machine (`desktop/myapp`,
which wakes it if idle), a machine (`desktop`) or `all`. `set-status` accepts `working`, `standby`,
`waiting-task`, `usage-limit`, `offline`.

### Watching the hub: `dashboard`

`agent-coord dashboard` is a live view of the hub in your terminal, refreshed every few seconds, in pages. You
never have to remember a key: a tab bar at the top shows every page with its key and highlights the one you are
on, and a key bar at the bottom lists what you can press on that page (keys drawn as buttons, wrapped onto a
second line in a narrow window rather than cut). `?` opens a page with every key.

- **0 Overview** (where it starts): a menu of the other pages, each with its key and a one-line summary —
  sessions per status, open todos and in how many projects, alerts, recent messages — plus the latest activity.
  Pick a page with its number, or with ↑/↓ and Enter.
- **1 Sessions**: every session with its status, task and age; ↑/↓ select, Enter shows one session's details
  (status, task, last action, project and its open todos, folder, model, start time).
- **2 Todos**: the projects with open todos and how many each has; Enter shows that project's todos. `t`
  switches between the projects in use now and all projects.
- **3 Alerts**: the active alerts and the recent ones.
- **4 Messages**: the latest messages between sessions.
- **5 Settings**: the state of the alerts, and an assistant that sets them up for you (see
  [Alerts on Telegram, step by step](#alerts-on-telegram-step-by-step)); also desktop notifications, and
  stopping the alerts.

`0` or `Esc` goes back to the overview from any page, `1`-`5` jump to a page, `Tab` / `Shift-Tab` to the next or
previous one, `←` (or Backspace) from a detail page back to its list, `r` refreshes now and `q` quits. It raises the same alerts as the supervisor below (a session lost, at its usage
limit or waiting for a task too long; the hub unreachable), computed by the view itself, so it needs neither
Telegram nor a running supervisor. `--once` prints everything as a single page instead (with `--all-todos`, the
todos of every project).

Todos belong to a project, not to a session: every session working in the same repository shares one list, and
`T40` is that project's T40. So the view groups them by project, each with the sessions working on it now and,
for every open todo, its id, text, who wrote it and how long ago. When a session says "do T40", the view shows
what T40 is without interrupting the session.

From a Claude Code session, the `/coord-dashboard` command opens it in a new terminal window next to the
session (a tmux pane when you work in tmux, else your desktop's terminal on Linux, Terminal.app on macOS);
`agent-coord dashboard --window` does the same from a shell. Over SSH, where no window can be opened, it prints
the command to run in a terminal of your own.

### Alerts in the background: `supervise`

`supervise` is an optional watcher that sends alerts while no view is open. It is off unless
`~/.config/agent-coord/supervisor.toml` exists.

#### Alerts on Telegram, step by step

The easy way: open the dashboard, press `5` (Settings) and choose **Set up Telegram alerts**. It asks for the
bot's token (shown masked), checks it with Telegram, asks you to press Start in your bot, finds your chat by
itself, sends you a test message, saves everything and offers to start the supervisor in the background. `Esc`
cancels at any step, and nothing is written until the end.

By hand, the same steps:

1. In Telegram, write `/newbot` to **@BotFather** and follow its steps; it gives you a token like
   `1234567:AAF…`. Keep it private.
2. Open your new bot in Telegram and press **Start** (a bot can't write to you before that).
3. Find your chat id: `curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates"` and look for
   `"chat":{"id":…}`.
4. Put the token in a private file, not in `supervisor.toml`:
   ```bash
   printf 'TELEGRAM_BOT_TOKEN=<TOKEN>\n' > ~/.config/agent-coord/telegram.env
   chmod 600 ~/.config/agent-coord/telegram.env
   ```
5. In `~/.config/agent-coord/supervisor.toml`:
   ```toml
   alert_chat_id = "<chat id>"
   bot_dir = "~/.config/agent-coord"
   token_file = "telegram.env"
   ```
6. Try it once: `agent-coord supervise --once` (Telegram says the supervisor started), then run it in the
   background with `agent-coord service install --supervisor`.

The background service doesn't see the variables of your shell, which is why the token goes in a file. The
variables `AGENT_COORD_TELEGRAM_TOKEN` and `AGENT_COORD_ALERT_CHAT_ID` still override the files when set, e.g.
for a one-off run.

#### Other ways to alert

Without Telegram, `alerts_via = "desktop"` shows each alert as a desktop notification instead (`notify-send` on
Linux, from `libnotify-bin` on Debian/Ubuntu; the notification center on macOS), and needs no token (the
Settings page sets this up too):

```toml
alerts_via = "desktop"
```

Every Telegram key, including reusing the files of a bot you already run:

```toml
interval_seconds = 60
alert_chat_id = "123456"          # or read it from a bot's files, below
# Reuse the files of a Telegram bot you already run (nothing is read unless bot_dir is set):
# bot_dir = "~/mybot"
# token_file = ".env"               # in bot_dir; holds token_key = <token>
# token_key = "TELEGRAM_BOT_TOKEN"
# chat_file = "bot.toml"            # in bot_dir; a TOML file holding the chat id at chat_key
# chat_key = "admin_chat_id"        # dotted for tables, e.g. "telegram.admin_chat_id"
# Hand alerts to that bot on the agent-coord channel instead of Telegram (Telegram stays the fallback):
# alerts_via = "channel"
# bot_process = "mybot.main"        # `python3 -m mybot.main` running = the bot is up
# project = "mybot"                 # the supervisor's identity is <host>/<project>/superv
```

To keep it running in the background, `agent-coord service install --supervisor` installs and starts it as a
user service (systemd on Linux, launchd on macOS). It does so only if the supervisor could start: the config
loads, it has a way to alert (a token and chat id, or desktop notifications), and no other supervisor already runs on this machine.
`agent-coord service uninstall --supervisor` stops and removes it.

Exit codes: `0` success, `1` usage or data error, `3` hub (or peer) unreachable.

## Uninstall

1. Stop and remove the services, if installed: `agent-coord service uninstall` and, for the supervisor,
   `agent-coord service uninstall --supervisor` (each disables and
   removes the systemd user unit on Linux, or boots out and removes the launchd agent on macOS).
2. Remove the plugin in Claude Code: `/plugin uninstall agent-coord@agent-coord`, and
   `/plugin marketplace remove agent-coord`.
3. Optionally delete the data and settings: `~/.local/share/agent-coord/` (hub and backups),
   `~/.config/agent-coord/`, `~/.cache/agent-coord/`, the `~/.local/bin/agent-coord` link and its clone, and,
   if you created it, `~/.ssh/agent_coord_ed25519*` plus its line in each peer's `~/.ssh/authorized_keys`.

## Development

The code uses only the Python standard library; the tests need `pytest` too (`pip install pytest`, or your
distribution's `python3-pytest`):

```bash
python3 -m pytest -q
```

The tests use temporary hub files and never touch a real hub or your configuration. The ones for the Redis
backend start their own throwaway `redis-server` on a free port; without `redis-server` installed they are
skipped and the SQLite ones still run. `ruff check` is used for linting.

## License

MIT, see [LICENSE](LICENSE).
