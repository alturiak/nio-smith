Setup
===
There are four ways to run the bot. The Docker image, the Debian package and the Nix flake bring everything it needs,
running it from source is for other systems, and for changing its code.

## Table of contents
- [Docker image](#docker-image): Docker or Podman on amd64 and arm64
  - [Upgrading](#upgrading)
- [Debian package](#debian-package): Debian 13 (trixie) and later, and Ubuntu 26.04 and later, on amd64 and arm64
  - [Upgrading](#upgrading-1)
- [NixOS](#nixos): the Nix flake for NixOS on x86_64 and aarch64, also for running the bot with Nix elsewhere
  - [Upgrading](#upgrading-2)
- [Running from source](#running-from-source): everything else
  - [Upgrading](#upgrading-3)

For all of them:
- [Configuration](#configuration)
  - [Recovery key](#recovery-key)
  - [Who can use the bot](#who-can-use-the-bot)
  - [Verifying the bot](#verifying-the-bot)
  - [Homeservers using OAuth 2.0](#homeservers-using-oauth-20)
  - [The homeserver's address](#the-homeservers-address)
  - [Moving to another homeserver](#moving-to-another-homeserver)
  - [Configuration and data folders](#configuration-and-data-folders)
- [Upgrade paths](#upgrade-paths): which releases to run in between when coming from an older one
  - [Switching to matrix-rust-sdk](#switching-to-matrix-rust-sdk)

## Docker image
Since 1.0.0, there's an image for amd64 and arm64 with the bot, the included plugins and all they require, for Docker and
Podman: `code.pack.rocks/alturiak/nio-smith`, with the tags `1.0.0` (one release), `1` (the latest 1.x release) and
`latest`.

Put the configuration into a folder, here `config`, readable by the user with the id 1000, as which the bot runs, but best
not by others, as it contains the bot's password. Start with the sample:
```
mkdir config
docker run --rm code.pack.rocks/alturiak/nio-smith:1 cat /app/sample.config.yaml > config/config.yaml
```
Edit `config/config.yaml`, see [Configuration](#configuration), then start the bot and watch its log:
```
docker run -d --name nio-smith --restart unless-stopped -v ./config:/config:ro -v nio-smith-data:/data code.pack.rocks/alturiak/nio-smith:1
docker logs -f nio-smith
```
The bot's store with its encryption keys and the plugins' data are kept in the volume mounted to `/data`: back it up. A
folder mounted there instead of a volume has to belong to the user 1000. Set the time zone of the plugins' timers with
e.g. `-e TZ=Europe/Berlin`.

There's an example for Docker Compose in [`packaging/compose.yaml`](../packaging/compose.yaml).

### Upgrading
Coming from a release before 1.0.0, see [Upgrade paths](#upgrade-paths) first. Back up the bot's data, pull the new
image, and create the container again with the same options:
```
docker stop nio-smith
docker run --rm --volumes-from nio-smith code.pack.rocks/alturiak/nio-smith:1 tar -C /data -czf - . > nio-smith-backup.tar.gz
docker pull code.pack.rocks/alturiak/nio-smith:1
docker rm nio-smith
docker run -d --name nio-smith ...
```
With Docker Compose, that's `docker compose pull` and `docker compose up -d`. The tag `1` never brings a new major
version: change the tag for that. [BREAKING.md](BREAKING.md) lists what to do for a new release, if anything.

**Plugins:** how to configure the included ones and install others is described in
[Plugins with the Docker image](../plugins/README.md#docker-image).

## Debian package
Since 1.0.0, there are packages for Debian 13 (trixie) and later on amd64 and arm64, in an APT repository. They run the
bot as the systemd service `nio-smith`, with a user of its own, and use Debian's Python packages, which are updated with
the system. Debian fixes security issues in them, but some known ones stay open for a long time, see its
[security tracker](https://security-tracker.debian.org/tracker/), e.g. for
[Pillow](https://security-tracker.debian.org/tracker/source-package/pillow) and
[aiohttp](https://security-tracker.debian.org/tracker/source-package/python-aiohttp). Only what Debian doesn't have is
part of the package: `howlongtobeatpy`, `urlextract`, the Rust module `smith_matrix`, and a newer version of
`dateparser`. As root:
```
curl -fsSL https://code.pack.rocks/api/packages/alturiak/debian/repository.key -o /etc/apt/keyrings/code.pack.rocks-alturiak.asc
cat > /etc/apt/sources.list.d/nio-smith.sources <<EOF
Types: deb
URIs: https://code.pack.rocks/api/packages/alturiak/debian
Suites: stable
Components: main
Signed-By: /etc/apt/keyrings/code.pack.rocks-alturiak.asc
EOF
apt update
apt install nio-smith
cp /usr/share/doc/nio-smith/examples/sample.config.yaml /etc/nio-smith/config.yaml
chown root:nio-smith /etc/nio-smith/config.yaml
chmod 640 /etc/nio-smith/config.yaml
```
Edit `/etc/nio-smith/config.yaml`, see [Configuration](#configuration), then start the bot with
`systemctl start nio-smith` and see its log with `journalctl -u nio-smith`. The bot's store with its encryption keys and
the plugins' data are in `/var/lib/nio-smith`: back it up. It's kept when the package is removed, as is `/etc/nio-smith`, even with `apt purge`.

The packages are also attached to the [releases](https://code.pack.rocks/alturiak/nio-smith/releases), to install them
without the repository: `apt install ./nio-smith_<version>-1_amd64.deb`.

**Ubuntu:** the same packages and commands are for Ubuntu 26.04 and later: Ubuntu 26.04 and 26.10 have all packages they need
in the required versions, and the release tests pass on both. Ubuntu 24.04's Python is too old. The component
`universe` has to be enabled, as it is by default on most installations. Some of the Python packages, e.g.
`python3-aiohttp`, are in `universe`, whose security updates are mostly part of Ubuntu Pro. Minimal installations, e.g. in
containers, leave out `/usr/share/doc`: download the sample configuration instead of copying it:
```
curl -fsSL https://code.pack.rocks/alturiak/nio-smith/raw/tag/v1.0.1/sample.config.yaml -o /etc/nio-smith/config.yaml
```

### Upgrading
Coming from a release before 1.0.0, see [Upgrade paths](#upgrade-paths) first. Back up the bot's data, then upgrade the
package:
```
systemctl stop nio-smith
cp -a /var/lib/nio-smith /root/nio-smith-backup
apt update
apt install nio-smith
systemctl start nio-smith
```
`apt upgrade` installs new releases as well, together with those of all other packages, including new major versions: read
[BREAKING.md](BREAKING.md) before. Without the repository, install the new release's package as before.

**Plugins:** how to configure the included ones and install others is described in
[Plugins with the Debian package](../plugins/README.md#debian-package).

## NixOS
Since 1.0.0, the repository is a [Nix flake](https://wiki.nixos.org/wiki/Flakes) with a package of the bot and a NixOS
module, for x86_64 and aarch64. The module runs the bot as the systemd service `nio-smith`, with a user of its own. The
Python packages are those of NixOS 26.11, and the Rust module `smith_matrix` is built from source, as there's no binary
cache: that takes ten minutes or more. The release tests pass with the flake's package on x86_64, it hasn't been built on
aarch64 yet. `!help` always shows the commit it was built from, also for a release.

Flakes have to be enabled, with `nix.settings.experimental-features = [ "nix-command" "flakes" ];` in the NixOS
configuration. Add the flake and its module to the system's `flake.nix`:
```nix
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  inputs.nio-smith.url = "git+https://code.pack.rocks/alturiak/nio-smith?ref=refs/tags/v1.0.1";

  outputs = { nixpkgs, nio-smith, ... }: {
    nixosConfigurations.heart-of-gold = nixpkgs.lib.nixosSystem {
      modules = [
        ./configuration.nix
        nio-smith.nixosModules.default
        { services.nio-smith.enable = true; }
      ];
    };
  };
}
```
After `nixos-rebuild switch`, as root:
```
install -m 640 -g nio-smith /run/current-system/sw/share/nio-smith/sample.config.yaml /etc/nio-smith/config.yaml
```
Edit `/etc/nio-smith/config.yaml`, see [Configuration](#configuration), then start the bot with
`systemctl start nio-smith` and see its log with `journalctl -u nio-smith`. The file isn't part of the NixOS
configuration, as it contains the bot's password, which every user of the system could read in the Nix store. The bot's
store with its encryption keys and the plugins' data are in `/var/lib/nio-smith`: back it up.

| Option of `services.nio-smith` | Default | |
|---|---|---|
| `enable` | `false` | run the bot |
| `configDir` | `"/etc/nio-smith"` | the folder of `config.yaml` and the plugins' configuration |
| `pluginDirs` | `[ ]` | folders with [other plugins](../plugins/README.md#nixos) |
| `extraPythonPackages` | `ps: [ ]` | Python packages other plugins need, e.g. `ps: [ ps.tabulate ]` |
| `package` | the flake's | the package to run |

By default, the flake uses the version of nixpkgs it was tested with, whose Python packages only get security updates with
the bot's releases. To get them with those of the system, add
`inputs.nio-smith.inputs.nixpkgs.follows = "nixpkgs";`: NixOS 26.11 or later is needed then.

Without NixOS, the package runs with Nix on other Linux systems, using the working directory like when
[running from source](#running): `nix run "git+https://code.pack.rocks/alturiak/nio-smith?ref=refs/tags/v1.0.1"`.

### Upgrading
Coming from a release before 1.0.0, see [Upgrade paths](#upgrade-paths) first, and read [BREAKING.md](BREAKING.md). Back up
the bot's data, set the new release's tag in the system's `flake.nix`, then upgrade:
```
systemctl stop nio-smith
cp -a /var/lib/nio-smith /root/nio-smith-backup
nix flake update nio-smith
nixos-rebuild switch
systemctl start nio-smith
```

**Plugins:** how to configure the included ones and install others is described in
[Plugins on NixOS](../plugins/README.md#nixos).

## Running from source

### Clone the repository
Clone the repository to a path of your choice, e.g. `nio-smith`. For a more stable experience, it's recommended to check
out the latest tag:
```
git clone --branch v1.0.1 https://code.pack.rocks/alturiak/nio-smith.git nio-smith
```

If you really want the latest development commits, e.g. to submit PRs, check out HEAD:
```
git clone https://code.pack.rocks/alturiak/nio-smith.git nio-smith
```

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

`requirements.txt` doesn't include the plugins' requirements, see
[Plugins when running from source](../plugins/README.md#running-from-source). Poetry installs those of the included plugins
as well.

To install exactly the packages the release was tested with instead, those of the bot and of all included plugins, checking
their checksums (Linux x86_64 and aarch64, Python 3.13 and 3.14):

```
pip install --require-hashes -r requirements.lock
```

### `smith_matrix`

The bot's Matrix client on matrix-rust-sdk is the Python module
`smith_matrix`, built from `rust/`. Its version has to match the bot's.

On Linux x86_64 and aarch64 (64-bit ARM, e.g. a Raspberry Pi with a 64-bit system) with glibc 2.28 or later,
`requirements.txt` (or `poetry install --no-root`) installs it from the release on code.pack.rocks, for
the release you've checked out. If you've checked out HEAD, that's the module of the latest release, the bot logs a warning if its version doesn't match: build it from source then.

On other platforms (macOS, 32-bit ARM, musl, Windows), build it from source. This needs a Rust toolchain from
[rustup](https://rustup.rs), a C compiler (e.g. `apt install build-essential`), several GB of RAM and some minutes:
```
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
pip install ./rust
```
Repeat `pip install ./rust` after upgrading the bot.

### Running

Change to the bot's directory if you haven't already:
```
cd nio-smith
```

Before the first start, copy the sample configuration file and edit it, see [Configuration](#configuration):
```
cp sample.config.yaml config.yaml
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
`plugins.portal.portal`. If plugins of the same name are found in several folders, the first one is loaded. See
[Installing other plugins](../plugins/README.md#installing-other-plugins).

### Upgrading
See [Upgrade paths](#upgrade-paths) for the releases to run in between when coming from an older one, and back up the bot's
store and the plugins' data. If you've checked out a tag, switch to the latest one:
```
git fetch
git checkout v1.0.1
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
it, as it installs `smith_matrix` of the same version. If you've built `smith_matrix` from source, build it again.
Install the plugins' requirements again as well, as they may have changed.

Then [start the bot](#running) as usual.

**Plugins:** how to configure the included ones, install their requirements, and install others is described in
[Plugins when running from source](../plugins/README.md#running-from-source).

## Configuration
The bot is configured in `config.yaml`, a copy of [`sample.config.yaml`](../sample.config.yaml), whose comments describe
all options. The `matrix` section must be modified at least. Where the file belongs:

| | `config.yaml` | store and plugins' data |
|---|---|---|
| Docker image | `/config`, mounted from a folder | `/data`, a volume |
| Debian package, NixOS | `/etc/nio-smith` | `/var/lib/nio-smith` |
| Running from source | the working directory | the working directory |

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

If `storage.store_passphrase` is set, the file is encrypted with it. To show the key:
- Docker image: `docker exec nio-smith python /app/main.py --show-recovery-key`
- Debian package, as root: `runuser -u nio-smith -- env NIO_SMITH_CONFIG_DIR=/etc/nio-smith
  NIO_SMITH_DATA_DIR=/var/lib/nio-smith nio-smith --show-recovery-key`
- NixOS, as root: `nio-smith-admin --show-recovery-key`
- Running from source: `python main.py --show-recovery-key`, with the same options as the bot

The passphrase also encrypts the bot's session (`rust/session.json`). Without a passphrase, whoever can read the store has
the bot's keys and session.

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
the bot's password. The bot logs in to them with a device code, the device authorization grant
([MSC4341](https://github.com/matrix-org/matrix-spec-proposals/pull/4341)), or if the server doesn't offer that,
[with a browser](#logging-in-with-a-browser):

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

- **Wrong account**: if you approve the login with another account than the bot's, e.g. as your browser is logged in with
  your own, the bot logs out of it again and exits. Start it again and use a private window.
- **Session ended**: if the bot's session is ended on the OAuth 2.0 server (e.g. revoked by an admin, or the refresh
  token expired), the bot logs a new code (or address) and waits for the approval again, logging in as the same device and keeping its
  keys. Ending the session deletes the device on the homeserver with its keys, which the bot uploads again. Messages
  sent to encrypted rooms before the bot is back can't be read by it.
- **Cross-signing**: on an account without cross-signing keys, the bot uploads its new keys without a password. To
  replace existing ones (see `replace_cross_signing_keys`), the homeserver asks for approval: the bot logs a URL of the
  account's settings, where the account's owner allows resetting the cross-signing keys; the bot tries again every 15
  seconds for 30 minutes.
- **Switching**: changing `matrix.login` of a bot that has been running keeps its device: the bot logs in again as the
  same device with the new method. From `browser` to `device_code`, its session goes on without a new login, if the server
  offers device codes. A bot that hasn't moved from matrix-nio yet doesn't take over matrix-nio's device
  with `device_code` or `browser`, as the move needs a password login: with `matrix.accept_nio_room_key_loss: true` (see
  [Switching to matrix-rust-sdk](#switching-to-matrix-rust-sdk)), it logs in as a new device, its keys come from the key
  backup if a recovery key is set.

#### Logging in with a browser
If the homeserver's OAuth 2.0 server doesn't offer device codes, the bot stops with `... doesn't offer logging in with a
device code`. It can log in with the authorization code grant then
([MSC2964](https://github.com/matrix-org/matrix-spec-proposals/pull/2964)), which every such server has:

```yaml
matrix:
  user_id: "@bot:example.org"
  login: browser
  homeserver_url: https://example.org
```

The bot logs an address:
```
Log in the bot as @bot:example.org: open https://auth.example.org/authorize?... in a browser and log in as @bot:example.org, within 20 minutes. ...
```
Open it, log in as the bot's account and allow the login. The server then sends your browser to the bot, at
`http://127.0.0.1:<port>/`, which only works if the browser runs on the bot's machine. If it runs on another one, the
browser can't open that page. Either:
- copy the page's address from the browser and run on the bot's machine, within a few minutes:
  ```
  curl '<address>'
  ```
  Keep the quotes, and don't share the address: until the bot has used it, it lets others log in as the bot.
- or set a fixed port, e.g. `login_port: 8765` in the `matrix` section, and forward it before opening the address:
  ```
  ssh -L 8765:127.0.0.1:8765 <bot's machine>
  ```

The bot only listens on `127.0.0.1` and only while it waits for a login. With the Docker image, `127.0.0.1` is the
container's own, and there's no `curl` in it. Open the copied address with Python there instead:
```
docker exec nio-smith python -c "import sys, urllib.request; urllib.request.urlopen(sys.argv[1])" '<address>'
```
Everything else is as with a device code.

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

The Docker image, the Debian package and the NixOS module set both folders. Plugins writing files next to their code themselves don't work
with a read-only plugin folder.

## Upgrade paths
Which releases to run on the way to the current one, by the release you come from:

| From | Path |
|---|---|
| v0.3.0 or later, v0.2.0 without `matrix.backend: nio` | directly to v1.0.1 |
| v0.2.0 with `matrix.backend: nio` | v0.2.0 → v0.3.1 → v1.0.1 |
| v0.0.11 to v0.1.2 | v0.x → v0.3.1 → v1.0.1 |
| v0.0.2 to v0.0.10 | v0.0.x → v0.0.11 → v0.3.1 → v1.0.1 |
| v0.0.1 | v0.0.1 → v0.0.2 → v0.0.11 → v0.3.1 → v1.0.1 |

A bot on v0.1.1 or v0.1.2 that already runs with `matrix.backend: rust` can skip v0.3.1, too.

**Before upgrading,** back up the bot's store and the plugins' data (`plugins/<name>/` in the data folder): earlier
versions can't read converted data. See [BREAKING.md](BREAKING.md) for what each release changes.

**On the way,** start each release of your path once and wait until the bot has logged in, before moving on to the next
one. The Docker image, the Debian package and the Nix flake only exist since 1.0.0, earlier releases have to be
[run from source](#running-from-source).

The bot and its plugins convert their data and state when a new version first reads them, but conversions from very old
formats are dropped after a while. That's what each step is for:

- **[v0.0.2](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.2)** converts the plugins' pickle files
  of v0.0.1 (`plugins/<name>.pkl`) to json.
- **[v0.0.11](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.11)** is the last release converting
  plugin data from before v0.0.3 (`plugins/<name>/<name>.pkl`, `plugins/<name>.json`) to `plugins/<name>/<name>.json`
  (see [BREAKING.md](BREAKING.md#plugin-data-from-before-v003)).
- **[v0.3.1](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.3.1)** is the latest release with matrix-nio. It
  always moves the bot to matrix-rust-sdk and takes over the room keys of matrix-nio's store (its `docs/SETUP.md`,
  "Switching to matrix-rust-sdk"). 1.0.0 and later can't, and refuse to start on a matrix-nio store the bot hasn't moved
  from, see [Switching to matrix-rust-sdk](#switching-to-matrix-rust-sdk).
- **[v1.0.1](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v1.0.1)** still converts everything since v0.0.11,
  e.g. the data of dates and quote (v0.0.14) and the plugins' state of the old plugin interface (v0.1.0).

### Switching to matrix-rust-sdk

Since 1.0.0, the bot always runs on matrix-rust-sdk: matrix-nio has been removed. A bot that still runs on matrix-nio,
on a release before v0.3.0, has to run the latest release with matrix-nio (v0.3.1) once first, see
[Upgrade paths](#upgrade-paths): it always moves the bot to matrix-rust-sdk, taking over the room keys of matrix-nio's
store, which 1.0.0 can't. The switch is described in its `docs/SETUP.md`.

1.0.0 refuses to start if it finds a matrix-nio store (`<store_filepath>/<user_id>_<device_id>.db`) the bot hasn't moved
from, i.e. without `<store_filepath>/rust/migration.json`, naming the upgrade path. If you can't run v0.3 first, set
`matrix.accept_nio_room_key_loss: true`: the bot then moves to a new device of matrix-rust-sdk on its first start, signed
with the bot's cross-signing keys, and logs out matrix-nio's device, but only the room keys in the key backup are kept.
Messages from before the switch whose keys aren't in it, and those sent while the bot was down, can't be decrypted.
`matrix.device_id` names the store of matrix-nio's device to move from; without it, the bot moves from the only device
matrix-nio has a store of. A bot without a matrix-nio store, or which has moved from it, starts as usual.
