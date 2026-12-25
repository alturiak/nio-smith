Nio Smith
===
[![Built with matrix-rust-sdk](https://img.shields.io/badge/built%20with-matrix--rust--sdk-brightgreen)](https://github.com/matrix-org/matrix-rust-sdk)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
[![Documentation Status](https://readthedocs.org/projects/nio-smith/badge/?version=latest)](https://nio-smith.readthedocs.io/en/latest/?badge=latest)
[![#nio-smith](https://img.shields.io/matrix/nio-smith:matrix.org?color=blue&label=Join%20%23nio-smith)](https://matrix.to/#/!rdBDrHapAsYdvmgGMP:pack.rocks?via=pack.rocks)

A plugin-based bot for [@matrix-org](https://github.com/matrix-org), supporting room version 12 and ready for the upcoming invisible crypto.  
Written in python, originally based on [matrix-nio](https://matrix-nio.readthedocs.io/en/latest/nio.html) (and [nio-template](https://github.com/anoadragon453/nio-template) by [@anoadragon453](https://github.com/anoadragon453)), now with 
lots of improvements on top.  

Since 1.0.0, the bot runs on a Matrix client built on the official
[matrix-rust-sdk](https://github.com/matrix-org/matrix-rust-sdk) (the default since v0.2.0, optional since v0.1.1).  
It replaced matrix-nio, which isn't well maintained and implements none of Matrix 2.0, and needed workarounds for
cross-signing, verification, room version 12 and bugs in its device store.  
matrix-rust-sdk is maintained by the Matrix.org Foundation and Element, and Element X is built on it.  

A bot still on matrix-nio switches with the last release with matrix-nio (v0.3) first, which keeps its identity and
encrypted history, see [docs/SETUP.md](docs/SETUP.md#upgrade-paths) and [docs/RUST_REWRITE.md](docs/RUST_REWRITE.md).

Pull Requests and [feedback](https://matrix.to/#/#nio-smith:pack.rocks) welcome. :-)

## Features
Compatible with [Matrix 1.20](https://spec.matrix.org/v1.20/), the current version of the specification.  
All accepted MSCs and how far the bot supports them: [docs/MSCs.md](docs/MSCs.md).

### Encryption and trust
- ✔ end-to-end encryption (E2EE) out of the box, transparent to plugins
- ✔ the bot's device is cross-signed: users can verify the bot like any other user, by comparing emoji in a direct chat,
  without the bot needing a recovery key
- ✔ invisible crypto on by default, as clients are moving towards warning about or ignoring devices that aren't
  cross-signed by their owner: such devices get no room keys in encrypted rooms and their messages are ignored
  ([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)). Can be turned off with
  `exclude_insecure_devices: false`.
- ✔ the bot's device keys go with its encrypted to-device messages
  ([MSC4147](https://github.com/matrix-org/matrix-spec-proposals/pull/4147))
- ✔ key backup, on by default: the bot backs up its cross-signing keys and room keys on the homeserver (secret storage
  and server-side key backup), encrypted with a recovery key it creates (`matrix.key_backup`,
  `matrix.recovery_key`)
- ✔ recovery of the cross-signing keys: if they're lost with the store directory, the bot restores them from secret
  storage with its recovery key (`matrix.recovery_key`), instead of replacing them
- ✔ recovery of room keys: if the store directory is lost, the bot restores them from the backup with its recovery key,
  and can decrypt earlier messages

### Login
- ✔ password login, which servers using matrix-authentication-service still offer as a compatibility layer (see
  [Compatibility](#compatibility))
- ✔ OAuth login, Matrix 2.0's next-generation authentication, with the device authorization grant for clients without
  a browser ([MSC4341](https://github.com/matrix-org/matrix-spec-proposals/pull/4341), `matrix.login: device_code`): the
  bot logs a URL and a code, an admin approves the login in a browser
- ✔ OAuth login with the authorization code grant, for servers which don't offer device codes
  ([MSC2964](https://github.com/matrix-org/matrix-spec-proposals/pull/2964), `matrix.login: browser`): the bot logs an
  address, an admin approves the login there, and the browser is sent to the bot
- ✔ replacing existing cross-signing keys (see [BREAKING.md](docs/BREAKING.md#cross-signing-keys)) after an OAuth
  login: the bot logs where to approve it in a browser
  ([MSC4312](https://github.com/matrix-org/matrix-spec-proposals/pull/4312)) and tries again. With a password login on
  servers using matrix-authentication-service, the bot can only confirm it with its password, which they don't accept.
  Creating the first keys of an account isn't affected.

### Commands
- ✔ configurable command prefix
- ✔ fuzzy command matching, for the autocorrect victims among us
- ✔ unknown commands are ignored silently, so the bot doesn't clash with other bots using the same prefix
- ✔ up to 10 commands per message, one per paragraph
- ✔ `help` lists the commands of the plugins available in the room it's asked in

### Behaviour in rooms
- ✔ joins rooms on invite, optionally only from specified accounts, direct chats are always accepted
- ✔ follows room upgrades, moving room-specific settings to the new room
- ✔ only users linked in a message are mentioned
  ([MSC3952](https://github.com/matrix-org/matrix-spec-proposals/pull/3952)), the whole room only when a plugin asks for
  it: a nick in a quote doesn't notify anyone
- ✔ edits according to the spec: the bot edits its messages only if their content changed, and doesn't run commands from
  edited messages
- ✔ waits as long as the homeserver asks when it's rate-limited, to avoid losing messages

### For plugin developers
- ✔ plugins are loaded on startup: place a plugin in the `plugins` directory
- ❌ loading plugins at runtime
- ✔ plugins can be developed in their own git repositories inside `plugins/`
- ✔ reactions as buttons, with hooks that expire after a number of new messages
- ✔ timers that survive restarts, and hooks that plugins can add, remove and expire at runtime
- ✔ exceptions in plugins don't take down the bot

### Running the bot
- ✔ lightweight: one `config.yaml` and a store directory, no database, web interface or container needed
- ✔ container image, package for Debian and Ubuntu, and Nix flake with a NixOS module, for amd64 and arm64
- ✔ survives temporary homeserver outages, e.g. during restarts
- ✔ follows Debian stable: never needs a newer Python or newer system libraries than Debian stable ships, and keeps
  running on the previous one for six months after a new release
- ✔ tested before each release against two federated homeservers, with a public list of all accepted MSCs and how far
  the bot supports them ([docs/MSCs.md](docs/MSCs.md))
- ❌ user management

## Plugins
See [plugins/README.md](plugins/README.md) for further details on plugin capabilities. Plugins are written with the
plugin interface `smith_api`, see [docs/PLUGINS.md](docs/PLUGINS.md).

## AI-Use in development
After nearly abandoning the project, I recently picked it up again, making good use of Claude Code. So, as a heads-up,
in case that doesn't fit your expectations: release v0.0.10 is the last one without significant AI contributions.

## Setup
[docs/SETUP.md](docs/SETUP.md) describes how to set up and upgrade the bot, with the Docker image, the Debian package, on
NixOS or from source.

## Requirements

The baseline for everything the bot needs from the operating system, like the Python version and system libraries, is
[Debian stable](https://www.debian.org/releases/stable/) (currently Debian 13 "trixie"): it never requires anything
newer than Debian stable ships. Older systems, like Debian oldstable, aren't supported. When a new Debian stable is
released, the previous one stays supported for six more months, then these minimums are raised as far as the new one
allows. Python packages installed with `pip install -r requirements.txt` aren't affected and may be newer than
Debian's own packages. Optional dependencies, e.g. those of single plugins, may require newer versions too.

The Docker image, the package for Debian and Ubuntu, and the Nix flake (with the packages of NixOS 26.11) bring all of
the following. It only has to be installed for running the bot from source:

- python 3.13 or later (be aware that specific plugins might require newer python versions).
- `smith_matrix`, nio-smith's module on [matrix-rust-sdk](https://github.com/matrix-org/matrix-rust-sdk), the bot's
  Matrix client, installed from the release on Linux x86_64 and aarch64, built from source elsewhere (see
  [SETUP.md](docs/SETUP.md#smith_matrix))
- [PyYAML](https://pypi.org/project/PyYAML/) for the configuration of the bot and its plugins
- [jsonpickle](https://pypi.org/project/jsonpickle/) for storing plugin data (below 5.0)
- [markdown-it-py](https://pypi.org/project/markdown-it-py/) for formatting messages written in Markdown
- [Pillow](https://pypi.org/project/Pillow/) for image-handling
- [aiohttp](https://pypi.org/project/aiohttp/) for fetching images
- optional: [uvloop](https://pypi.org/project/uvloop/) for a faster event loop, used if installed (not available on
  Windows)
- optional: [rapidfuzz](https://github.com/rapidfuzz/RapidFuzz) for fuzzy command matching and nick linking (yes, it's
  worth it). Without it,
  commands have to be spelled correctly and nicks have to match display names exactly, except for case.

See [plugins/README.md](plugins/README.md) for further details on additional plugin requirements.

## Compatibility
The bot logs in with the user name and password of its account (`m.login.password`), or with a device code
or a browser on homeservers using OAuth 2.0 (`matrix.login: device_code` or `browser`, see "Homeservers using OAuth 2.0" in
[docs/SETUP.md](docs/SETUP.md)). For the password login, the homeserver has to offer it:
- the homeserver lists `m.login.password` among its login flows: check with
  `curl https://<homeserver>/_matrix/client/v3/login`
- the bot's account has a password on the homeserver: accounts created through single sign-on (SSO) often have none
- if the homeserver only allows logging in through SSO, or Synapse's `password_config.enabled` is set to
  `only_for_reauth`, the bot can't log in

Homeservers offering password login, unless their admins have turned it off:
- [Synapse](https://github.com/element-hq/synapse), also with password providers such as LDAP
- Synapse with [matrix-authentication-service](https://github.com/element-hq/matrix-authentication-service), through
  its compatibility layer for older clients, if passwords are enabled in its configuration (`passwords.enabled`).
  Replacing the bot's existing cross-signing keys needs approving in a browser there, see above.
- [Dendrite](https://github.com/element-hq/dendrite)
- [Conduit](https://conduit.rs) and its forks, e.g. [continuwuity](https://continuwuity.org) and
  [Tuwunel](https://github.com/matrix-construct/tuwunel)

matrix.org uses matrix-authentication-service and offers password login. Other hosted homeservers, e.g. those run by
Element Matrix Services (EMS), depend on their configuration: they work if they offer password login as described above.

## Versions
nio-smith follows [semantic versioning](https://semver.org). Its public interface, which breaking changes are about:
- `smith_api`, the plugin interface ([PLUGINS.md](docs/PLUGINS.md)). `smith_api.API_VERSION` rises with each release
  adding to it, so that plugins can require the version they're written for (`Plugin(api=)`).
- The communication between the bot and the homeserver: what the bot needs from the homeserver and from other clients,
  i.e. the Matrix version, ways to log in, room versions, encryption and which devices it trusts (see
  [Compatibility](#compatibility)).
- `config.yaml`, the command line of `main.py` and its environment variables ([SETUP.md](docs/SETUP.md)).
- The data and state the bot keeps. Upgrading converts them, but earlier versions may not be able to read them afterwards.
- The requirements of the bot, e.g. the minimum version of Python.

The bundled plugins with their commands, configuration and data aren't part of it, nor is anything else in `core/`. The
version of a release depends on its most significant change:
- **Major** (1.0.0 → 2.0.0): breaking changes to the public interface.
- **Minor** (1.0.0 → 1.1.0):
  - new plugins
  - additions to the public interface, e.g. to `smith_api`, new options, or support for another feature of Matrix
  - other changes to how the bot itself behaves, and deprecations
  - breaking changes in bundled plugins: removing a plugin, command or option, or anything else that requires action
    when upgrading, e.g. a new requirement. They're listed in [BREAKING.md](docs/BREAKING.md) and in the release notes.
- **Patch** (1.0.0 → 1.0.1):
  - all other changes to bundled plugins, including new commands and options
  - fixes that don't change how the bot is meant to behave

Before 1.0.0, breaking changes raised the minor version (0.1.0 → 0.2.0), and all others the patch version.

### Supported versions
The latest release gets all fixes. After 1.0.0, the last release series with matrix-nio and the old plugin interface,
v0.3, is only kept alive and secure for six months after the release of 1.0.0, as a chance to move plugins of the old
interface to `smith_api`: serious security issues are fixed in patch releases (v0.3.1, v0.3.2, ...), nothing else
changes. They aren't run through the release tests. Earlier series get no fixes: upgrade to the latest release, see
[Upgrade paths](docs/SETUP.md#upgrade-paths).

## Breaking changes
Please see [docs/BREAKING.md](docs/BREAKING.md) for a list of breaking changes.

## Project Structure
Please see [docs/STRUCTURE.md](docs/STRUCTURE.md) for a description of the project structure and included files.
