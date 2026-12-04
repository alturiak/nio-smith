Nio Smith
===
[![Built with matrix-nio](https://img.shields.io/badge/built%20with-matrix--nio-brightgreen)](https://github.com/poljar/matrix-nio)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
[![Documentation Status](https://readthedocs.org/projects/nio-smith/badge/?version=latest)](https://nio-smith.readthedocs.io/en/latest/?badge=latest)
[![#nio-smith](https://img.shields.io/matrix/nio-smith:matrix.org?color=blue&label=Join%20%23nio-smith)](https://matrix.to/#/!rdBDrHapAsYdvmgGMP:pack.rocks?via=pack.rocks)

A plugin-based bot for [@matrix-org](https://github.com/matrix-org),  
written in python using
[matrix-nio](https://matrix-nio.readthedocs.io/en/latest/nio.html),  
supporting end-to-end-encryption out of the box.  
It's based on the lovely [nio-template](https://github.com/anoadragon453/nio-template) by [@anoadragon453](https://github.com/anoadragon453)

Pull Requests and [feedback](https://matrix.to/#/#nio-smith:pack.rocks) welcome. :-)

## Plugins
See [plugins/README.md](plugins/README.md) for further details on plugin capabilities.

## Features
- ✔ dynamic plugin-loading (on startup), just place your plugin in the `plugins`-directory
- ✔ transparent end-to-end encryption (E2EE)
- ✔ cross-signing: users can verify the bot by comparing emoji in a direct chat with it
- ✔ configurable command-prefix
- ✔ fuzzy command matching (for the autocorrect-victims among us)
- ✔ silently ignores unknown commands to avoid clashes with other bots using the same command prefix
- ✔ dynamic population of `help`-command with plugins valid for the respective room
- ✔ autojoin channels on invite (can be restricted to specified accounts, direct chats are always accepted)
- ✔ follow room upgrades, moving room-specific settings to the new room
- ✔ resilience against temporary homeserver-outages (e.g. during restarts)
- ✔ resilience against exceptions caused by plugins
- ✔ simple rate-limiting to avoid losing events to homeserver-side ratelimiting
- ❌ dynamic plugin-loading (at runtime)
- ❌ user-management

## AI-Use in development
After nearly abandoning the project, I recently picked it up again, making good use of Claude Code. So, as a heads-up,
in case that doesn't fit your expectations: release v0.0.10 is the last one without significant AI contributions.

## Matrix 2.0 roadmap
[Matrix 2.0](https://matrix.org/blog/2024/10/29/matrix-2.0-is-here/) mostly concerns clients: Simplified Sliding Sync
and MatrixRTC (calls) aren't needed by the bot, and its media requests already use authenticated media. These parts
are relevant (all accepted MSCs and their support: [docs/MSCs.md](docs/MSCs.md)):

### Next-generation authentication (OAuth via matrix-authentication-service)
- ✔ password login, which servers using matrix-authentication-service still offer as a compatibility layer
- ❌ OAuth login (e.g. the device authorization grant for clients without a browser), not supported by matrix-nio
- ❌ replacing existing cross-signing keys (see [BREAKING.md](docs/BREAKING.md#cross-signing-keys)): servers using matrix-authentication-service
  require approving it in a browser ([MSC4312](https://github.com/matrix-org/matrix-spec-proposals/pull/4312)), the bot
  can only confirm it with its password. Creating the first keys of an account isn't affected.

### Invisible crypto
Clients are moving towards warning about or ignoring devices that aren't cross-signed by their owner.
- ✔ the bot's device is cross-signed, users can verify the bot by comparing emoji
- ✔ devices that aren't cross-signed by their owner are excluded in encrypted rooms: they don't get the bot's room keys,
  and their messages are ignored ([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)). Can be
  turned off with `exclude_insecure_devices: false`.
- ✔ the bot's device keys are included in its encrypted to-device messages
  ([MSC4147](https://github.com/matrix-org/matrix-spec-proposals/pull/4147))
- ❌ key backup and recovery: if the store directory is lost, the bot can't decrypt earlier messages anymore, and its
  cross-signing keys are replaced

matrix-nio doesn't implement these parts of Matrix 2.0. They're built in the bot itself, relying on some of
matrix-nio's internals, or would require moving to a library based on matrix-rust-sdk.

## Setup
[docs/SETUP.md](docs/SETUP.md) contains a short guide on getting you started with the bot.

## Requirements

The baseline for everything the bot needs from the operating system, like the Python version and system libraries, is
[Debian stable](https://www.debian.org/releases/stable/) (currently Debian 13 "trixie"): it never requires anything
newer than Debian stable ships. When a new Debian stable is released, these minimums are raised as far as it allows.
Python packages installed with `pip install -r requirements.txt` aren't affected and may be newer than Debian's own
packages. Optional dependencies, e.g. those of single plugins, may require newer versions too.

- python 3.13 or later (be aware that specific plugins might require newer python versions).
- [matrix-nio](https://matrix-nio.readthedocs.io/en/latest/nio.html) 0.26.x with end-to-end-encryption enabled
  (`matrix-nio[e2e]`). Newer versions need checking first, as the bot relies on some of its internals.
- [PyYAML](https://pypi.org/project/PyYAML/) for the configuration of the bot and its plugins
- [jsonpickle](https://pypi.org/project/jsonpickle/) for storing plugin data (below 5.0)
- [commonmark](https://pypi.org/project/commonmark/) for formatting messages written in Markdown
- [Pillow](https://pypi.org/project/Pillow/) for image-handling
- [aiofiles](https://pypi.org/project/aiofiles/) for file-handling
- [requests](https://pypi.org/project/requests/) for fetching images
- [pycryptodome](https://pypi.org/project/pycryptodome/) for the bot's cross-signing keys
- [vodozemac](https://pypi.org/project/vodozemac/) for emoji verification (installed with `matrix-nio[e2e]`)
- [aiohttp](https://pypi.org/project/aiohttp/) for handling connection errors (installed with matrix-nio)
- optional: [uvloop](https://pypi.org/project/uvloop/) for a faster event loop, used if installed (not available on
  Windows)
- optional: [fuzzywuzzy](https://github.com/seatgeek/fuzzywuzzy) for fuzzy command matching and nick linking (yes, it's
  worth it), with [python-Levenshtein](https://pypi.org/project/python-Levenshtein/) to speed it up. Without it,
  commands have to be spelled correctly and nicks have to match display names exactly, except for case.

See [plugins/README.md](plugins/README.md) for further details on additional plugin requirements.

## Breaking changes
Please see [docs/BREAKING.md](docs/BREAKING.md) for a list of breaking changes.

## Project Structure
Please see [docs/STRUCTURE.md](docs/STRUCTURE.md) for a description of the project structure and included files.
