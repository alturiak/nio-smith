Breaking changes
===
Changes that require action when upgrading, newest first. Releases are listed under "Recent" for two months after
their release, then under "Past". What counts as a breaking change is described in
[Versions](../README.md#versions).

Since v0.1.0, nio-smith follows semantic versioning: patch releases (e.g. v0.1.2) never contain breaking changes, so
they aren't listed here.

## Unreleased
Breaking changes on the `master` branch that haven't been released yet.

None yet.

## Recent
### v1.0.0 (2026-12-24)
#### matrix-nio is removed
The bot always runs on matrix-rust-sdk, through the module `smith_matrix` of the same version (see
[SETUP.md](SETUP.md#smith_matrix)). Without matrix-nio, the room keys of its store can't be taken over anymore: a bot
that has never run on matrix-rust-sdk has to run v0.3 once first, which always moves it, see
[Upgrade paths](SETUP.md#upgrade-paths). After that, 1.0.0 needs no further steps.
- The bot refuses to start if it finds a matrix-nio store it hasn't moved from (no `migration.json` in
  `<store_filepath>/rust/`), naming the upgrade path. `matrix.accept_nio_room_key_loss: true` starts it anyway: it moves
  to a new device as before, taking over the cross-signing keys, but only the room keys in the key backup are kept.
  Bots without a matrix-nio store, or which have moved from it, start as usual.
- `matrix.backend` is ignored with a warning, also `nio`, as in v0.3: remove it.
- `matrix.device_id` is only read to find matrix-nio's store, `matrix.device_name` defaults to `nio-smith`.
- `smith_api`: `ctx.bot.backend` is always `rust`, as is `FakeBot.backend` in tests (it was `nio`).
- `requirements.txt` no longer installs matrix-nio, pycryptodome, vodozemac and aiofiles; uninstall them if nothing else
  needs them. The same goes for fuzzywuzzy and python-Levenshtein, replaced by rapidfuzz: without it, commands and names
  have to match exactly. Plugins federation_status, friendly_frontends, rss, uptimerobot and wiki need aiohttp, which
  matrix-nio installed before (wiki needs wikipedia no longer): install their `requirements.txt` (see
  [SETUP.md](SETUP.md#install-python-dependencies)), otherwise they're skipped with
  `Skipping plugin {name}, module aiohttp is missing.`

#### The old plugin interface is removed
The old plugin interface (`core.plugin.Plugin`, `core.bot_commands.Command`, `core.chat_functions`, `core.timer`, and
the nio-like clients, rooms and events its plugins got), deprecated since v0.1.0, is removed together with matrix-nio. A
plugin importing `core.plugin` or matrix-nio is skipped when the bot starts, with
`Skipping plugin {name} in {folder}: it imports {module}, it's written for ...`, also where matrix-nio is still
installed. All bundled plugins use `smith_api`. To update a plugin of your own, see
[Moving from the old interface](PLUGINS.md#moving-from-the-old-interface): a plugin rewritten for `smith_api` still takes
over the data and the dynamic registrations the old interface stored, so you can rewrite it after upgrading.

#### Plugins cashup, coingecko and sonarr are removed
Deprecated since v0.1.0, they're removed rather than ported to `smith_api`: `sonarr` used matrix-nio directly, `cashup`
and `coingecko` the old plugin interface, both removed in 1.0.0. Their configuration and data in `plugins/cashup/`,
`plugins/coingecko/` and `plugins/sonarr/` are left as they are, delete them when you don't need them anymore. A copy
of the plugin kept in a plugin folder of your own (`--plugin-dir`) won't load anymore, as the old plugin interface is
removed.

### v0.3.0 (2026-12-23)
#### Security fixes that change what users can do
- `!youtube`, `!federation_update` and `!federation global` need power level 50 (`power_level` in the plugins'
  configurations).
- Commands, clicks on buttons, direct chats and invites are limited per user, see `limits` in `sample.config.yaml`. Set them to
  0 for the behaviour before.
- The bot leaves direct chats others are invited to later, if `matrix.botmasters` is set. This only applies to direct
  chats it joins from this version on.
- Plugin sample is only loaded if `plugins.allowlist` names it.
- Users the bot has verified whose identity changes are ignored in encrypted rooms until they verify it again.
- `storage.store_passphrase` also encrypts the recovery key and the bot's session. Earlier versions can't read them: going back
  needs a new login and `matrix.recovery_key`. `main.py --show-recovery-key` shows the key.
- The recovery key and the texts of messages aren't logged anymore, and all files the bot writes are only readable for its
  own user, including the log file.

#### Plugin manage_bot: not loaded without rooms
An empty `manage_bot_rooms` offered its commands everywhere, also in direct chats, where everyone is an admin. List at least
one room.

#### Plugin federation_status: private addresses
Servers on private and other non-public addresses are only checked with `allow_private_addresses: true`. Set it if your
homeserver has such an address in the bot's network, it's reported as offline otherwise.

#### Plugin dates: birthdays
Adding a birthday that's stored already needs the permission to change it. The whole room is only notified (`@room`) of
birthdays the birthday person or a user with `power_level` has added, not of those stored before the plugin kept who added
them: they have to be added again for that.

#### Plugins quote and projects: sharing with other rooms
`!quote_share` needs power level 50 in the other room too, `!project share` the power level of its moderators.

#### Plugins echo and pick: answers are notices
Other bots don't react to notices, so nobody can use the bot to send them commands. Markdown in the text is shown as it is.

#### Data of the old plugin interface
Data is only read if it consists of objects of the plugins' own classes, dates, times and simple values, as other classes
could run code. This is the case for all bundled plugins. The same goes for plugins of
your own using the old interface: for the state, only functions of plugins are restored besides that. A file with anything
else is kept as a copy, named in the log, and the plugin starts without it.

#### Mentions in plugins
Only links made with `User.link()`, `Member.link()` or `user_link()` mention users, links to matrix.to in other text don't
anymore, e.g. in text from users or websites. See
[Text from users and websites](PLUGINS.md#text-from-users-and-websites).

#### The bot always runs on matrix-rust-sdk
`matrix.backend: nio` is ignored, with a warning at every start: a bot kept on matrix-nio with it moves to
matrix-rust-sdk on its first start, once, as bots without the option have since v0.2.0. It takes over the bot's
cross-signing keys and room keys and logs out the old device, so users don't have to verify the bot again (see
[Switching to matrix-rust-sdk](SETUP.md#switching-to-matrix-rust-sdk)). 1.0.0 removes matrix-nio and can't take over the
room keys of its store anymore: a bot that has run v0.3 once can be upgraded to 1.0.0 without further steps. Before
upgrading a bot with `matrix.backend: nio`:
- Back up the store (`storage.store_filepath`) and the plugins' data.
- Install `smith_matrix`, the module of the same version: `pip install -r requirements.txt` on Linux x86_64, built from
  source elsewhere (see [SETUP.md](SETUP.md#smith_matrix)). Without it, the bot doesn't start. Keep matrix-nio installed
  for the first start, which takes over the room keys of its store.
- Keep `matrix.device_id` for that start if matrix-nio has stores of several devices.

Afterwards, remove `matrix.backend` and `matrix.device_id` from `config.yaml`.

#### Room upgrades by others than botmasters
If `matrix.botmasters` is set, the bot only follows a room upgrade by itself if a botmaster has upgraded the room. If
somebody else has, it joins the new room once a botmaster invites it, then moves its settings as before. It says so in the
log, and in the old room if it may still post there, which upgrades usually prevent. Without this, anyone sharing a room with the bot could get it into any other room. Without botmasters,
nothing changes. Direct chats are still accepted from anyone.

#### markdown-it-py is required
It replaces commonmark for converting the bot's messages from Markdown: install the requirements again
(`pip install -r requirements.txt`), the bot doesn't start without it. commonmark can be uninstalled if nothing else
needs it. Links to `javascript:`, `vbscript:`, `file:` and `data:` addresses are shown as text now.

#### projects: repositories and tokens
Only moderators (`moderator_level`) can set a project's repository. The access tokens in `tokens` are only sent over https,
and to other ports than 443 only if they're configured for `host:port` instead of the host. They're only used for projects
whose repository was set in one of the rooms in the new option `token_rooms`: add the ids of your rooms there, no token is
used otherwise. For projects from before the update, all rooms showing them have to be listed, or the repository set again.

#### Limits for messages
The bot runs at most 10 commands per message, and sends texts of more than 10000 characters without converting them from
Markdown.

#### Deprecations
- `matrix.backend`: has no effect anymore, and is removed in 1.0.0.
- The old plugin interface (`core.plugin.Plugin` and everything listed under v0.1.0's deprecations), deprecated since
  v0.1.0, is removed in 1.0.0, together with matrix-nio. Plugins using it keep working until then; their warning now
  names 1.0.0: `Plugin {name} uses the old plugin interface (core.plugin), which is deprecated and will be removed in
  1.0.0.` To update a plugin of your own, see [PLUGINS.md](PLUGINS.md#moving-from-the-old-interface).
- Plugins cashup, coingecko and sonarr: removed in 1.0.0.

### v0.2.0 (2026-12-21)
#### matrix-rust-sdk is the default client
Without `matrix.backend` in `config.yaml`, the bot runs on [matrix-rust-sdk](https://github.com/matrix-org/matrix-rust-sdk)
(`rust`) instead of matrix-nio. On its first start after upgrading, it moves from its matrix-nio device to a new one,
once: it takes over the bot's cross-signing keys and room keys and logs out the old device, so users don't have to
verify the bot again (see [Switching to matrix-rust-sdk](SETUP.md#switching-to-matrix-rust-sdk)). Before upgrading:
- Back up the store (`storage.store_filepath`) and the plugins' data: going back to matrix-nio afterwards needs a new
  `matrix.device_id`.
- Install `smith_matrix`, the module of the same version: `pip install -r requirements.txt` on Linux x86_64, built from
  source elsewhere (see [SETUP.md](SETUP.md#smith_matrix)). Without it, the bot doesn't start. Keep matrix-nio installed
  for the first start, which takes over the room keys of its store.
- The new device is named `nio-smith` unless `matrix.device_name` is set (matrix-nio's default was `nio-template`).
  `matrix.device_id` is only needed with `matrix.backend: nio`.

To stay on matrix-nio for now, set `matrix.backend: nio`. The bot then warns at every start that matrix-nio is removed
in 1.0.0, which can't take over the room keys of its store anymore: switch before upgrading to 1.0.0, see
[Upgrade paths](SETUP.md#upgrade-paths).

#### Plugin dates: numeric dates are read day first
`10.01.2027` and `10/01/2027` are January 10, no longer October 1, and `10.1.` is the next January 10, no longer October
1 or 10:01. Set `date_order: MDY` in `dates.yaml` to read them month first. Dates are shown as `Sa., 25.05.2030`
instead of `2030-05-25`, yearly ones as `Mi., 22.09.` instead of `September 22`.

#### Deprecations
- Plugin dates: `!date_add`, `!date_list`, `!date_next` and `!date_show` are replaced by `!date <name> <date>`,
  `!dates`, `!date` and `!date <name>`, and will be removed in a later release.

### v0.1.0 (2026-12-14)
#### The bot backs up its keys
With encryption enabled, the bot backs up its cross-signing keys and room keys on the homeserver (`matrix.key_backup`,
on by default), encrypted with a recovery key it creates on its first start, logs once and saves in its store as
`recovery_key`. Keep a copy outside the store, e.g. in a password manager, see
[SETUP.md](SETUP.md#recovery-key). The bot's existing secret storage or key backup it can't read is replaced under the
same conditions as its cross-signing keys: if the bot is the account's only session or `replace_cross_signing_keys` is
set. Set `matrix.key_backup: false` to turn the backup off.

#### Plugins rewritten for smith_api take over their data and state
Plugin federation_status converts the servers it has checked to plain JSON. Plugins songlinks, youtube and
friendly_frontends take over the rooms they're turned on in, and xkcd its pending announcements, from
`<name>_state.json` of the old plugin interface, which is set aside as `<name>_state.json.old`. Earlier versions can't
read the converted data and don't find the rooms anymore: back up the plugins' data before upgrading to be able to go
back.

#### Plugin federation_status: requires cryptography 50.0.0 and dnspython 2.9.2
The earlier versions have security advisories.

#### Deprecations
- The old plugin interface (`core.plugin.Plugin`, `core.bot_commands.Command`, the helpers of `core.chat_functions`,
  `core.membership`, `core.roommap` and `core.version` used by plugins, and everything from matrix-nio: `command.client`,
  `command.room`, `command.event`, `plugin.get_client()`, the clients, rooms and events handed to hooks, timers, buttons
  and room upgrade handlers, `from nio import ...`) is deprecated, replaced by `smith_api`. Plugins using it keep working
  until it's removed in a later release, announced here, and are loaded with the warning
  `Plugin {name} uses the old plugin interface (core.plugin), which is deprecated and will be removed in a future release.`,
  and one warning for each part of matrix-nio they use, which stops working first. All bundled plugins except the
  deprecated cashup, coingecko and sonarr use `smith_api`. To update a plugin of your own, see
  [PLUGINS.md](PLUGINS.md#moving-from-the-old-interface).
- Plugin songlinks: the item `API-key` in `plugins/songlinks/songlinks.yaml` is renamed to `api_key`. `API-key` is still
  read for now, with a warning to rename it.

### v0.0.14 (2026-12-13)
#### A plugin folder given to main.py adds to the bundled plugins
The bot always loads the plugins in `plugins` next to `main.py`. A folder given as the second argument
(`python main.py config.yaml myplugins`) is searched after it, like those given with the new option `--plugin-dir` or in
`NIO_SMITH_PLUGIN_DIRS`, instead of replacing it: a plugin found in both is loaded from `plugins`, the other one is
skipped with a warning. To leave out bundled plugins, add them to `plugins.denylist` in `config.yaml`.

#### A configuration file given to main.py sets the configuration folder
The configuration of plugins is read from `plugins/<name>/<name>.yaml` next to the bot's configuration file, its new
configuration folder (`--config-dir`, `NIO_SMITH_CONFIG_DIR`), and their data from `plugins/<name>/` in the data folder
(`--data-dir`, `NIO_SMITH_DATA_DIR`), both the working directory by default (see
[SETUP.md](SETUP.md#configuration-and-data-folders)). Nothing changes if the bot is started with `python main.py`, or
with a configuration file in its working directory. If the configuration file is in another folder, the plugins'
configuration files are still read from `plugins/<name>/` in the working directory, with a warning: move them next to
the configuration file.

#### Plugin federation_status
##### Requires cryptography and dnspython instead of pytz
The federation_status plugin reads certificates with [cryptography](https://pypi.org/project/cryptography/), which
also reads expired ones, and looks up SRV records with [dnspython](https://pypi.org/project/dnspython/), instead of
using `pytz`: install them with `pip install -r plugins/federation_status/requirements.txt`, or the plugin is skipped
on start. `pytz` can be removed if no other software needs it.

##### Servers are checked from the bot
The plugin checks the homeservers itself, and asks the bot's homeserver whether it reaches them. Servers the bot's
homeserver can't reach are reported as offline, even if the bot or the federation tester reaches them. Servers whose
certificates are invalid, e.g. self-signed, or whose keys aren't signed are offline: set `verify_certificates: false`
in `plugins/federation_status/federation_status.yaml` if the bot's homeserver doesn't verify certificates either. The
federation tester (`federation_tester_url`) is only asked about the bot's homeserver, which is reported as offline if
the federation tester doesn't reach it, and about servers the bot or its homeserver doesn't reach, so it no longer
learns the names of all servers the bot shares rooms with. Servers can no longer be checked with the federation tester
alone.

#### Plugin quote: quotes are kept per room, in a new format
Each room only shows, searches and changes its own quotes, and `quote_links` and `quote_links_fuzzy` are set per room.
The plugin converts its data to a new format (plain JSON instead of jsonpickle objects) when it first reads it, after
saving a backup as `plugins/quote/quote.json.bak.{YYYYmmdd-HHMMSS}`. Earlier versions can't read the new format: to go
back to one, restore the backup. Quotes keep their ids and are assigned to the room they were added in. Quotes without
a room, e.g. those added on irc, are only shown once `legacy_room` in `plugins/quote/quote.yaml` is set to the room
they belong to. Nick linking settings are applied to every room with converted quotes.

If `manage_quote_rooms` is set to an admin room, quotes of other rooms can no longer be changed from there: add the rooms
with quotes to it, or remove it to allow changes in every room by users with power level 50. `quote_upgrade` has been
removed, quotes are converted automatically.

#### Plugin dates
##### Data is stored in a new format
The dates plugin converts its data to a new format (plain JSON instead of jsonpickle objects) when it first reads it,
after saving a backup as `plugins/dates/dates.json.bak.{YYYYmmdd-HHMMSS}`. Earlier versions can't read the new format:
to go back to one, restore the backup. Dates which had been entered with the time 00:00 are taken as dates without a
time of day, as they were shown. A birthday person is celebrated with a chat effect when a message contains their
current display name as a word of its own, no longer when it's part of a word (`al` in `verbal`), and when they're
mentioned or linked.

##### Reminders are posted at 08:00
Reminders of the day's dates and birthday announcements are posted at 08:00 in the bot's time zone, instead of right
after midnight. Set `reminder_time` in `plugins/dates/dates.yaml` for another time, e.g. `reminder_time: "00:00"` for
the previous behaviour. Reminders at the time of a date are posted at that time, as before.

##### Birthdays on February 29 are celebrated on February 28 in other years
The dates plugin announces birthdays on February 29 on February 28 in years without one, instead of only in leap years.
Set `leap_day: march_1` in `plugins/dates/dates.yaml` for March 1, `leap_day: leap_years_only` for the previous behaviour.

##### Everyone can delete the dates they added
`date_del` no longer needs power level 50 for dates a user has added and for their own birthday, and the new `date_edit`
follows the same rules. Entries added by others still need power level 50, configurable with `power_level` in
`plugins/dates/dates.yaml`. Entries added before this version have no record of who added them, so they need it too.

### v0.0.13 (2026-12-06)
#### Repository moved to code.pack.rocks
The repository moved from Codeberg to https://code.pack.rocks/alturiak/nio-smith. The repository on Codeberg is
archived and no longer receives new commits or releases. Point existing clones to the new location before pulling or
checking out a new release:
```
git remote set-url origin https://code.pack.rocks/alturiak/nio-smith.git
git fetch --tags origin
```
Clones of the GitHub mirror (https://github.com/alturiak/nio-smith) keep receiving updates and don't need to change.

#### The bot's messages only mention linked users and, if asked for, the room
The bot's messages state whom they mention (`m.mentions`, [MSC3952](https://github.com/matrix-org/matrix-spec-proposals/pull/3952)):
the users linked in them, e.g. with `Plugin.link_user()`. Clients notify only those, instead of everyone whose display
name appears in the text, and no longer the whole room for "@room" in the text. Plugins mentioning the whole room pass
`mention_room=True` to `send_message()`, `send_notice()`, their `respond_` variants or `replace_message()` and
`replace_notice()`, as the dates plugin does for birthdays.

#### Devices that aren't cross-signed are excluded in encrypted rooms
In encrypted rooms, the bot no longer shares its room keys with devices that aren't cross-signed by their owner, and
ignores commands, messages and reactions sent from them, as well as those sent unencrypted to encrypted rooms (e.g.
reactions from clients based on matrix-nio, which doesn't encrypt them)
([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)), like Element does. This affects users whose
client doesn't support cross-signing, or who haven't verified a new session with their other ones, as well as other bots
and bridges without cross-signing: they can't read the bot's messages in encrypted rooms anymore, and the bot logs
`Ignoring events in encrypted rooms ... from device ...` once per device. Verifying the bot in an encrypted direct chat
only works from a cross-signed device, as others can't read the bot's answers: the bot logs a warning about such
requests and tells the user in an unencrypted notice to verify their session first. Unencrypted rooms aren't affected.
To include these devices again, set `exclude_insecure_devices: false` in the `matrix` section of `config.yaml`.

#### Plugin xkcd
##### Renamed from xkcd_comic
The plugin `xkcd_comic` is now called `xkcd`, its command `xkcd` stays the same. Its configuration and data aren't moved
with it, as git leaves these untracked files in `plugins/xkcd_comic/`. To keep them:
- move `plugins/xkcd_comic/xkcd_comic.yaml` to `plugins/xkcd/xkcd.yaml`
- move `plugins/xkcd_comic/xkcd_comic.json` to `plugins/xkcd/xkcd.json`, which holds the number of the most recent comic
  known. Without it, the bot posts a notification about the current comic once.
- delete `plugins/xkcd_comic/` with the rest of its files, otherwise the bot logs a warning about it on every start
- replace `xkcd_comic` by `xkcd` in the `allowlist` or `denylist` in the `plugins` section of `config.yaml`, if it's
  listed there

The plugin no longer needs the Python package `xkcd`, which can be uninstalled.

##### room_list replaced by the command xkcd_auto
Moderators (power level 50) turn posting new comics to a room on or off with `xkcd_auto` now, instead of admins listing
the rooms as `room_list` in `xkcd.yaml`. The rooms of `room_list` are moved to the plugin's data the first time they're
needed, and the bot logs a warning about it. Afterwards, `room_list` is ignored and can be removed. Move the plugin's
configuration as described above first, otherwise its `room_list` isn't found.

#### Deprecations
- Plugins cashup, coingecko and sonarr: deprecated, they will be removed in a future release. They keep working until
  then, and log a warning when they're loaded.

### v0.0.12 (2026-11-29)
#### Python 3.13
The bot now requires Python 3.13 or later, the version of the current Debian stable release (Debian 13 "trixie"). The
operating system requirements follow Debian stable and are raised with each new release of it, see the README.
libolm is no longer needed, as matrix-nio uses vodozemac, which is installed with the Python dependencies.

#### Cross-signing keys
The bot now creates cross-signing keys for its account on start, so that users can verify it by comparing emoji in a
direct chat with it. Accounts without cross-signing keys need no action.

If the account already has cross-signing keys, e.g. because it has been logged in with Element, the bot can't use them,
as it doesn't have their private keys. If the bot is the account's only session, it replaces them on start, confirming
this with its password. Everyone who has verified the bot's account before has to verify it again.

If the account has other sessions, they would no longer be cross-signed after a replacement, so the bot keeps the keys.
It then logs an error on every start, naming the other sessions, and refuses verification requests. Clients have
announced that they will hide messages from devices that aren't cross-signed in encrypted rooms and stop sharing room
keys with them ([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)), so such a bot would neither
be shown nor be able to read commands in encrypted rooms. To avoid this, either
- log out the other sessions if they aren't needed anymore, the keys are replaced on the bot's next start, or
- set `replace_cross_signing_keys: true` in the `matrix` section of `config.yaml` to replace them anyway. The other
  sessions lose their trust in the account's identity, as they don't know the new keys.

Keys are only replaced if the server has keys the bot doesn't have, e.g. after losing
`<store_filepath>/cross_signing.json`, so the setting can stay enabled. Losing the whole store directory makes the bot
log in as a new session unless `device_id` is set, and the old one counts as another session until it is logged out.

#### Plugin data from before v0.0.3
Plugin data is no longer converted from the formats used before v0.0.3: pickle files (`plugins/<name>.pkl`,
`plugins/<name>/<name>.pkl`) and the json files of single-file plugins (`plugins/<name>.json`) aren't read anymore.
If you still have data in one of these formats, run [v0.0.11](https://github.com/alturiak/nio-smith/releases/tag/v0.0.11)
once before upgrading, it converts the data to `plugins/<name>/<name>.json`. Remaining `.pkl` files can be removed.

#### Deprecated methods of `Plugin`
The aliases deprecated since v0.0.5 have been removed. Plugins still using them have to call the current methods:

| removed          | use instead       |
|------------------|-------------------|
| `message`        | `send_message`    |
| `reply`          | `respond_message` |
| `notice`         | `send_notice`     |
| `reply_notice`   | `respond_notice`  |
| `react`          | `send_reaction`   |
| `replace`        | `replace_message` |
| `message_redact` | `redact_message`  |
| `message_delete` | `redact_message`  |

#### Single-file plugins
Plugins supplied as a single file (`plugins/<name>.py`), deprecated since v0.0.3, aren't loaded anymore. Move such a
plugin to `plugins/<name>/<name>.py`, along with its configuration (`plugins/<name>/<name>.yaml`) and data
(`plugins/<name>/<name>.json`). In the data, references to the plugin's classes have to be changed from
`"py/object": "plugins.<name>.` to `"py/object": "plugins.<name>.<name>.`.

### v0.0.11 (2026-11-28)
No breaking changes.

## Past
### v0.0.6 (2022-02-07)
#### Expandable messages
The optional arguments for
- `Plugin.send_message()`
- `Plugin.respond_message()`

have changed.  
`expanded_mesage` has been added as a new optional argument, moving optional argument `delay` by one 
  position. It is recommended to always use optional arguments explicitly, e.g. `plugin.respond_message(command, 
  "short text", expanded_message="long text", delay=200)` (https://github.com/alturiak/nio-smith/commit/1195cbb2633f1fb3f1fc8bf2f90d8a3e2f62fb26)

#### Nick linking
`Plugin.link_user()` now returns the unmodified `display_name` it has been originally given instead of `None` if the 
user is not on the room. This ensures that it always returns a valid nickname and removes the need for special 
handling within the plugin. (https://github.com/alturiak/nio-smith/commit/5a2af262da562f453c8414812c7e6b5b200b2085)

#### Renamed parameter of hooks
Optional parameter `room_id` of `Plugin.add_hook()`, `Plugin.del_hook()` and `Plugin.has_hook()` has been renamed to `room_id_list` to better reflect its usage.

### v0.0.3 (2020-12-31)
With release [v0.0.3](https://github.com/alturiak/nio-smith/releases/tag/v0.0.3), all included plugins are being 
moved to directories. Stored data will automatically be moved over if the bot has been run with
[v0.0.2](https://github.com/alturiak/nio-smith/releases/tag/v0.0.2) at least once.  
If you notice missing data after upgrading, make sure to check out
[v0.0.2](https://github.com/alturiak/nio-smith/releases/tag/v0.0.2) and run it once, before updating to
[v0.0.3](https://github.com/alturiak/nio-smith/releases/tag/v0.0.3) again.

### v0.0.2 (2020-12-26)
With Release [v0.0.2](https://github.com/alturiak/nio-smith/releases/tag/v0.0.2), the backend to store plugin data has 
changed from pickle files to json. 
- Please make sure you have `jsonpickle` installed (update requirements, e.g. `pip install -r requirements.txt`).
- One limitation of the new storage format is that you will not be able to store `Dict`s that use `int` as key since 
they will be loaded as `str` from now on. The old `.pkl`-file will be preserved. Please make sure, your plugins work 
with the new storage-backend before deleting it. 
  
### v0.0.1 (2020-12-26)
This release has been replaced by v0.0.2.