Setup
===

## Clone the repository
Clone the repository to a path of your choice, e.g. `nio-smith`. For a more stable experience, it's recommended to check
out the latest tag:
```
git clone --branch v0.3.1 https://code.pack.rocks/alturiak/nio-smith.git nio-smith
```

If you really want the latest development commits, e.g. to submit PRs, check out HEAD:
```
git clone https://code.pack.rocks/alturiak/nio-smith.git nio-smith
```
## Dependencies

### Install Python dependencies

Change to the folder created earlier:
```
cd nio-smith
```

Create and activate a virtual environment with Python 3.13 or later, e.g. with `apt install python3-venv` on
Debian/Ubuntu:

```
python3 -m venv env
source env/bin/activate
```

Install python dependencies:

```
pip install -r requirements.txt
```

Alternatively, install them with [Poetry](https://python-poetry.org) from `pyproject.toml`, into the activated virtual
environment (Poetry creates one of its own if none is active):
```
poetry install --no-root
```

To install all plugin requirements (specified in each plugin's `requirements.txt`), you may optionally run:
```
find plugins -name requirements.txt -exec pip install -r {} \;
```

To install exactly the packages the release was tested with instead, those of the bot and of all bundled plugins, checking
their checksums (Linux x86_64 and aarch64, Python 3.13 and 3.14):

```
pip install --require-hashes -r requirements.lock
```

### `smith_matrix`

The bot's Matrix client on matrix-rust-sdk is the Python module
`smith_matrix`, built from `rust/`. Its version has to match the bot's.

On Linux x86_64 with glibc 2.28 or later, `requirements.txt` (or `poetry install --no-root`) installs it from
the release on code.pack.rocks, for the release you've checked out. If you've checked out HEAD, that's the module of the
latest release, the bot logs a warning if its version doesn't match: build it from source then.

On other platforms (aarch64, macOS, 32-bit ARM, musl, Windows), build it from source. This needs a Rust toolchain from
[rustup](https://rustup.rs), a C compiler (e.g. `apt install build-essential`), several GB of RAM and some minutes:
```
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
pip install ./rust
```
Repeat `pip install ./rust` after upgrading the bot.

### Switching to matrix-rust-sdk

Since v0.3.0, the bot always runs on matrix-rust-sdk. A bot that ran on matrix-nio before moves to it on its first start
after upgrading, also with `matrix.backend: nio`, which is ignored with a warning. 1.0.0 removes matrix-nio, and can't
take over the room keys of its store anymore: a bot that has run v0.3 once is ready for it (see
[Upgrade paths](#upgrade-paths)). To switch:

1. Back up the store (`storage.store_filepath`) and the plugins' data (`plugins/<name>/` in the data folder).
2. Install `smith_matrix` as described above, and keep matrix-nio installed for the first start.
3. Remove `matrix.backend` from `config.yaml` if it's set. Optionally, set `storage.store_passphrase` to encrypt
   matrix-rust-sdk's store (`<store_filepath>/rust/`): it can't be read without it anymore.
4. Start the bot. On its first start, it syncs matrix-nio's device one last time, logs in as a new device signed with
   the bot's cross-signing keys, takes over its room keys, logs out the old device and continues from matrix-nio's last
   sync. Users don't have to verify the bot again, and commands sent while it was down are answered once. The first
   start takes longer, as matrix-rust-sdk syncs all rooms once.

On that start, `matrix.device_id` names the store of matrix-nio's device to move from. Without it, the bot moves from
the only device matrix-nio has a store of, and refuses to start if there are stores of several devices, naming them.
Afterwards, `matrix.device_id` isn't needed anymore.

Going back to matrix-nio afterwards needs a release before v0.3.0, a new `matrix.device_id` and the old device's store
(`<store_filepath>/<user_id>_<device_id>.db`) removed, as the old device has been logged out. matrix-nio logs in as a
new device then.

## Configuration

Copy the sample configuration file to a new `config.yaml` file.

```
cp sample.config.yaml config.yaml
```

Edit the config file. The `matrix` section must be modified at least.

### Recovery key

With encryption enabled, the bot backs up its keys on the homeserver (`matrix.key_backup`), encrypted with a recovery
key, which it creates on its first start and saves in its store as `recovery_key`:
```
Created the recovery key of @bot:example.org in /home/bot/store/recovery_key: with it, the bot's keys can be restored ...
```
Keep a copy outside the store, e.g. in a password manager. If the store is lost, set it as `matrix.recovery_key`: the
bot restores its cross-signing keys from secret storage with it, so that users don't have to verify it again, and keeps
using its backup instead of replacing it. It restores its room keys from the backup as well, keeping the bot's encrypted
history.

With `matrix.key_backup: false`, the bot doesn't upload any keys. A backup from before stays on the homeserver as it is,
turning the option on again continues it.

If `storage.store_passphrase` is set, the file is encrypted with it: show the key with
`python main.py --show-recovery-key`, with the same configuration as the bot. The passphrase also encrypts the bot's session
(`rust/session.json`). Without a passphrase, whoever can read the store has the bot's keys and session.

### Who can use the bot
- `matrix.botmasters` limits who can have the bot join rooms, not who can use it: everyone in a room it's in can, and
  direct chats are accepted from anyone, unless others are invited to them. In a direct chat, everyone has the power level
  of an admin: restrict commands to rooms in the plugins' configuration if that matters.
- `limits` in `config.yaml` limits the commands, direct chats and invites of a single user.
- All plugins found are loaded, unless `plugins.allowlist` names those to load, or `plugins.denylist` others. Some send
  what users write or link to other services, see their READMEs. A new release may bring new plugins.

### Verifying the bot
The bot can't compare emoji: it posts those it sees and confirms the verification by itself, so it's the user who has to
compare them. That protects the user against someone pretending to be the bot, not the bot against someone pretending to be
the user. The bot trusts every device cross-signed by its owner anyway, whether verified or not. To be sure without emoji,
compare the bot's master key, which it logs when it's created, with the one your client shows.

If the identity of a user the bot has verified changes, e.g. as they have reset it, the bot ignores their messages in
encrypted rooms until they verify it again, and logs a warning
([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)). Reactions some clients send unencrypted are
accepted even in encrypted rooms, although nothing proves who sent them: set `matrix.accept_unencrypted_reactions: false` if
that matters more to you than buttons working for users of these clients.

### Homeservers using OAuth 2.0

Homeservers delegating their accounts to an OAuth 2.0 server, e.g. Synapse with the
[Matrix Authentication Service](https://github.com/element-hq/matrix-authentication-service) (MAS), don't accept
the bot's password. The bot logs in to them with the device authorization grant
([MSC4341](https://github.com/matrix-org/matrix-spec-proposals/pull/4341)):

```yaml
matrix:
  user_id: "@bot:example.org"
  login: device_code
  homeserver_url: https://example.org
```

`user_password` isn't needed then. On its first start, the bot registers itself as a client of the homeserver's OAuth
2.0 server and logs a URL and a code:
```
Log in the bot as @bot:example.org: open https://auth.example.org/link in a browser, log in as @bot:example.org and enter the code 42XB7K, within 20 minutes
```
Open the URL on any device, log in as the bot's account, enter the code and allow the login. The bot then continues
starting. If nobody approves in time, it requests a new code and logs it again, waiting longer each time (up to an
hour) so an unattended bot doesn't keep asking; if the login is denied, it exits. Later starts restore the session from
the store without a new code. The access token is short-lived, the bot refreshes it and saves it in its store.

- **Session ended**: if the bot's session is ended on the OAuth 2.0 server (e.g. revoked by an admin, or the refresh
  token expired), the bot logs a new code and waits for the approval again, logging in as the same device and keeping its
  keys. Ending the session deletes the device on the homeserver with its keys, which the bot uploads again. Messages
  sent to encrypted rooms before the bot is back can't be read by it.
- **Cross-signing**: on an account without cross-signing keys, the bot uploads its new keys without a password. To
  replace existing ones (see `replace_cross_signing_keys`), the homeserver asks for approval: the bot logs a URL of the
  account's settings, where the account's owner allows resetting the cross-signing keys; the bot tries again every 15
  seconds for 30 minutes.
- **Switching**: changing `matrix.login` of a bot that has been running keeps its device: the bot logs in again as the
  same device with the new method. A bot that hasn't moved from matrix-nio yet doesn't take over matrix-nio's device
  with `device_code`, as the move needs a password login: it logs in as a new device, its keys come from the key backup
  if a recovery key is set.

### The homeserver's address
`matrix.homeserver_url` has to be the homeserver's own address with `https://`: the `base_url` in
`https://<server name>/.well-known/matrix/client`, if there is such a file. It mustn't redirect to another address: the bot
follows redirects, so whoever runs the server they lead to, or reads an unencrypted connection to it, may get the bot's
password and messages. The bot checks this when it starts, and logs a warning naming the address it's redirected to. It
doesn't notice an address that starts to redirect later. To check it by hand, look for a `Location` in the output of
`curl -I https://<address>/_matrix/client/versions`.

If the bot has used an address redirecting to a server you don't trust, or to `http://`, change its password and log out all
its sessions.

### Moving to another homeserver
The bot's store (`storage.store_filepath`) belongs to its account on the homeserver it was created with: it has the session
and the recovery key. Whoever runs another homeserver could take over the old account with the session, so the bot refuses to
start if `matrix.user_id` or the homeserver at `matrix.homeserver_url` doesn't fit the store. To move the bot to another
homeserver:

1. Stop the bot, and log out its session on the old homeserver, e.g. with Element.
2. Move the whole store folder away and keep it in a safe place: it has the recovery key of the old account.
3. Change `matrix.user_id`, `matrix.homeserver_url` and the password, check the address for typos, and start the bot.

If only the address of the homeserver changes, the store stays. The bot asks the address for the name of the homeserver. If
it doesn't get one and the host is another one than before, it doesn't start, and logs which file to delete if it is the same
homeserver. The name is what the server says about itself, so this protects against typos and other mistakes, not against a
server that lies about its name.

## Running

Change to the bots directory if you haven't already:
```
cd nio-smith
```

Make sure to source your python environment if you haven't already:

```
source env/bin/activate
```

Then simply run the bot with:

```
python main.py
```

By default, the bot will run with the config file at `./config.yaml` and load all plugins from the `plugins`-directory
next to `main.py`. You may optionally specify a different config-file, and further folders of plugins, which are searched
after `plugins` in the order given:
```
python main.py [configfile [plugins_directory]] [--plugin-dir <folder> ...] [--config-dir <folder>] [--data-dir <folder>]
```
e.g.
```
python main.py myconfig.yaml --plugin-dir ~/myplugins
```

Instead of `--plugin-dir`, the further folders may be set in the environment variable `NIO_SMITH_PLUGIN_DIRS`, separated
by `:`. Each plugin is a subfolder with a file of the same name, e.g. `~/myplugins/portal/portal.py`, imported as
`plugins.portal.portal`. If plugins of the same name are found in several folders, the first one is loaded.

### Configuration and data folders

The bot keeps its files in two places apart from its code, both the working directory by default:

- the configuration folder, set by `--config-dir` or `NIO_SMITH_CONFIG_DIR`: `config.yaml` and the plugins'
  configuration, `plugins/<name>/<name>.yaml`. The bot never writes there, it may be read-only. A configuration file given
  as the first argument sets it to its own folder.
- the data folder, set by `--data-dir` or `NIO_SMITH_DATA_DIR`: the store and the log file (relative paths in
  `config.yaml` are resolved against it), and `plugins/<name>/` with the plugins' data, the state of their dynamic
  commands, hooks and timers, and other files they write.

A plugin's configuration and data are found by its name, whichever plugin folder its code is in. If they aren't found in
these folders but where they were before, in `plugins/<name>/` in the working directory or next to the plugin's code,
they're read from there, with a warning naming where they belong: move them there. Data is written to the data folder.

This allows running the bot in a container, with its code in the image and its configuration and data in volumes, e.g.
`-v ./config:/config:ro -v ./data:/data` with `NIO_SMITH_CONFIG_DIR=/config` and `NIO_SMITH_DATA_DIR=/data`, and
`-v ./plugins:/plugins:ro` with `NIO_SMITH_PLUGIN_DIRS=/plugins` for plugins that aren't bundled. Plugins writing files
next to their code themselves don't work with a read-only plugin folder.

## Upgrading
If you've checked out a tag in step 1, switch to the latest tag.
```
git fetch
git checkout v0.3.1
```

If you've checked out HEAD, just do
```
git pull
```

`!help` shows the bot's version, and the number of commits since its release and the latest commit if the bot runs newer
code, read with git. If you deploy the bot's code without its git repository, e.g. by copying it to a server, write them
to the file `BUILD` next to `main.py` when deploying:
```
git describe --tags --long --dirty --match "v$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)" --abbrev=7 > BUILD
```

Run `pip install -r requirements.txt` (or `poetry install --no-root`) again with every upgrade: each release changes
it, as it installs `smith_matrix` of the same version. Install the plugins' requirements again if they
changed. If you've built `smith_matrix` from source, build it again.

Proceed with "Running" as usual.

### Upgrade paths
The bot and its plugins convert their data and state when a new version first reads them, but conversions from very old
formats are dropped after a while. Coming from an older release, run each release listed on your way at least once,
starting the bot until it has logged in, before moving on to the next one:

- **From v0.0.1:** run [v0.0.2](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.2), then
  [v0.0.11](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.11). v0.0.2 converts the plugins' pickle files
  (`plugins/<name>.pkl`) to json, v0.0.11 moves them to `plugins/<name>/`. Later releases read neither.
- **From v0.0.2 to v0.0.10:** run [v0.0.11](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.11), the last
  release converting plugin data from before v0.0.3 (`plugins/<name>/<name>.pkl`, `plugins/<name>.json`) to
  `plugins/<name>/<name>.json` (see [BREAKING.md](BREAKING.md#plugin-data-from-before-v003)).
- **From v0.0.11 or later:** upgrade directly. The current release converts everything since, e.g. the data of dates and
  quote (v0.0.14) and the plugins' state of the old plugin interface (v0.1.0).
- **On matrix-nio (before v0.2.0 without `matrix.backend: rust`, or `matrix.backend: nio` on v0.2.0), to 1.0.0 or
  later:** run the latest release of v0.3 once first, which moves the bot to matrix-rust-sdk (see
  [Switching to matrix-rust-sdk](#switching-to-matrix-rust-sdk)). 1.0.0 removes matrix-nio, and with it the migration's
  access to the room keys of matrix-nio's store: messages from before the switch could only be decrypted if their keys
  are in the key backup, those sent while the bot was down not at all.

Back up the bot's store and the plugins' data (`plugins/<name>/` in the data folder) before upgrading: earlier versions
can't read converted data, see [BREAKING.md](BREAKING.md) for what each release changes.