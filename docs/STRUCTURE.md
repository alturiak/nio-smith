Project structure
===

#### `main.py`

Reads the configuration, creates the backend on matrix-rust-sdk (`core/backend.py`), the room upgrader and the
plugin loader, and runs the backend with `core/callbacks.py` receiving its events: it logs in and syncs indefinitely.
It runs the plugins through their lifecycle: `PluginLoader.load()`
(find and import them), `start()` (data, state, start handlers), `start_scheduler()` after the first sync, and `stop()`
on `SIGINT` or `SIGTERM`, which lets running handlers finish for a few seconds and runs the plugins' stop handlers before
the client shuts down. A second signal stops the bot right away.

#### `sample.config.yaml`

The sample configuration file. People running your bot should be advised to
copy this file to `config.yaml`, then edit it according to their needs. Be sure
never to check the edited `config.yaml` into source control since it'll likely
contain sensitive details like an access token!

#### `core/bot_commands.py`

The command of the old plugin interface: a `Command` is created for each command a plugin of the old interface runs,
with the command line, its arguments and the nio-like client, room and event of `core/compat/client.py`.

#### `core/backend.py`

What the core sees of the Matrix client (`Backend`): rooms as of the last sync (`RoomInfo`), power levels, sending,
redacting, uploading, fetching events, edits, state, members and profiles, joining and leaving rooms, and running the
sync loop. Failed requests raise `smith_api.errors.MatrixRequestError`. Events reach the core once, as the types of
`smith_api`, through an `EventSink`. The plugin loader, the callbacks, room upgrades and the services of plugins are
built on it, so the Rust module can replace matrix-nio behind it. `open()` restores the client's state before the
plugins are loaded.

#### `core/nio_backend.py`

The backend on matrix-nio (`NioBackend`), since v0.3.0 only for the release tests, which move a bot from it to
matrix-rust-sdk (environment variable `NIO_SMITH_TEST_BACKEND=nio`): creates the client, restores its room state (`core/roomcache.py`), converts
its events, sets up cross-signing, verification, key backup and excluding insecure devices, logs in and syncs, logging
in again after connection errors. The other matrix-nio specific modules (`core/niosend.py`, `core/membership.py`,
`core/powerlevels.py`, `core/roomsummary.py`, `core/niofixes.py`, `core/devicestore.py`) are only used behind it.

#### `core/rust_backend.py`

The backend on the Rust module `smith_matrix` (`RustBackend`, see `rust/` below): keeps
the joined rooms as each sync returns them, decides by `matrix.exclude_insecure_devices` whose events to hand over from
the trust each event comes with, retries sending, redacting, joining and leaving while the homeserver rate-limits them
(`core/ratelimit.py`), sets up cross-signing, secret storage and key backup with the module, posts the verification
messages the module's reports call for (`core/verification_messages.py`), and forwards the module's log records, those
of the SDK's routine loggers at DEBUG.

#### `core/rust_migration.py`

Moves the bot from its matrix-nio device to a new one of matrix-rust-sdk on its first start: a last sync of the old
device and an export of its room keys (if matrix-nio is installed), a login as a new device, importing the cross-signing
and room keys, and logging out the old device. The switch and matrix-nio's last sync token, where the first sync of
matrix-rust-sdk continues, are kept in `<store_filepath>/rust/migration.json`.

#### `core/ratelimit.py`

What both backends share about rate limits: one queue per kind of request, so that retries don't compete, and whether a
kind has been rate-limited within the last minute (`Backend.rate_limited`).

#### `core/niosend.py`

Sending on matrix-nio, behind the nio backend: `room_send` tries again while the homeserver rate-limits events, sends
reactions encrypted, and refuses to send unencrypted events to encrypted rooms. `redact_event` redacts events.

#### `core/limits.py`

How often a single user may have the bot do something, e.g. run commands (`Limiter`), used by `core/callbacks.py`.

#### `core/webfetch.py`

Fetches images from addresses users or websites decide about: only public ones, checked for each redirect and by the name
resolution of the connection itself, and up to a maximum size.

#### `core/images.py`

Reads images from the web and writes those the bot sends, one after another in a thread of its own, so that the bot goes on
meanwhile. Images which are too large or take too long to read are refused. What all of them take together is limited, others
wait.

#### `core/legacydata.py`

Reads data and state of the old plugin interface (jsonpickle): only the plugins' own classes, dates and times, nothing that
would run code.

#### `core/storedjson.py`

Small values the bot keeps next to its store: the direct chats joined without a botmaster (`direct_chats.json`), and the
users whose identity has changed (`changed_identities.json`).

#### `core/homeserver.py`

Checks before the client is opened that the session in the store is from the homeserver at `matrix.homeserver_url`, so that
no other one gets it. The addresses used with the session are in `homeserver.json`, next to it. Warns if the address redirects to
another one, which matrix-rust-sdk follows, also with the password.

#### `core/events.py`

Converts events as JSON to the types of `smith_api` (`Message`, `Reaction`, `Edit`), and tells edits apart, for every
backend.

#### `core/messages.py`

The content of the bot's messages: Markdown converted to HTML, the plain-text body, mentions, link previews, edits
that only change something if the text differs, images with their BlurHash, and what plugins attach to messages
(`REF_KEY`, by plugin name, kept by edits; `core/smith_host.py` only reads it back from the bot's own messages). Sends
them through the backend.

#### `core/callbacks.py`

The `EventSink` receiving the events of the backend. Messages are checked for commands, which are run, otherwise they're
passed to the plugins' handlers, like reactions; edits go to the handlers of edits. Notices are only counted for what
expires after a number of messages. After each sync, the plugins' timers are started (after the first one) and the
room upgrader looks for upgraded rooms.

`on_invite` processes invites and decides whether to
join the room. Invites by botmasters (or by anyone, if there are none), to direct
chats and to the replacements of rooms upgraded by a botmaster are accepted, all others are
rejected without joining. Whether a room is a direct chat is checked using its
summary before joining, and again after joining, counting invited members too;
the bot leaves again if the room has other members.

#### `core/blurhash.py`

Calculates the [BlurHash](https://blurha.sh) of images the bot sends, which clients show as a placeholder while the
image is loading. It's implemented here, as the libraries available either need to be compiled or install themselves
under the same module name.

#### `core/chat_functions.py`

The helpers for sending of the old plugin interface, deprecated with it: `send_text_to_room`, `send_replace`,
`send_image`, `send_reaction`, `redact_event` and the like take the client plugins of the old interface get and send
through the backend, returning nio-like responses. The content they send is built by `core/messages.py`.

#### `core/config.py`

This file reads a config file at a given path (hardcoded as `config.yaml` in
`main.py`), processes everything in it and makes the values available to the
rest of the bot's code so it knows what to do. Most of the options in the given
config file have default values, so things will continue to work even if an
option is left out of the config file. Obviously there are some config values
that are required though, like the homeserver URL, username, access token etc.
Otherwise the bot can't function.

#### `core/startuplog.py`

Collects the warnings and errors of the bot's own loggers from when `core/config.py` has set up the logging, and
repeats them right before the backend logs `Logged in as` the first time, so that those logged while the plugins are
loaded don't scroll by unnoticed.

#### `core/crosssigning.py`

Creates the bot's cross-signing keys, uploads them and signs the bot's device with them, which matrix-nio doesn't
support. The private keys are kept in `<store_filepath>/cross_signing.json`. If the account already has cross-signing
keys the bot doesn't have, it restores them from secret storage with its recovery key (`core/keybackup.py`), otherwise
they're only replaced if `matrix.replace_cross_signing_keys` is set. Its encrypted to-device messages carry its signed
device keys (MSC4147), added to matrix-nio's Olm machine.

#### `core/keybackup.py`

Backs up the bot's keys on the homeserver, which matrix-nio doesn't support, unless `matrix.key_backup` is false: a
recovery key (`<store_filepath>/recovery_key`, or `matrix.recovery_key`), secret storage in the bot's account data
holding the cross-signing private keys and the backup key, and a server-side key backup signed by the bot's device and
master key, to which every room key in matrix-nio's store is uploaded after the sync that brought it. Which keys are
backed up is kept in `<store_filepath>/key_backup.json`. Secret storage or a backup the bot can't read is replaced under
the same conditions as cross-signing keys. It reads the room keys from matrix-nio's Olm machine
(`inbound_group_store`): check it before upgrading matrix-nio. With the recovery key, it restores the cross-signing keys from
secret storage for `core/crosssigning.py` if they're missing or don't match the server's, also with `matrix.key_backup`
off. Restoring room keys from the backup is left to matrix-rust-sdk.

#### `core/devicetrust.py`

Excludes devices that aren't cross-signed by their owner (MSC4153), unless `matrix.exclude_insecure_devices` is false:
queries the users' cross-signing keys, which matrix-nio doesn't know, checks the signatures, makes matrix-nio skip these
devices when sharing room keys and lets the backend drop messages and reactions sent from them in encrypted rooms.
Both nio patches rely on matrix-nio internals: check them before upgrading matrix-nio.

#### `core/devicestore.py`

A subclass of matrix-nio's default encryption store that also saves changed device display names. matrix-nio does not
persist them, so the same changes would be applied and logged again after every start. It relies on matrix-nio
internals: check it before upgrading matrix-nio, and remove it once the bug has been fixed there.

#### `core/errors.py`

Custom error types for the bot. Currently there's only one special type that's
defined for when a error is found while the config file is being processed.

#### `core/plugin.py`, `core/compat/plugin.py`

The old plugin interface, as described in [plugins/README.md](../plugins/README.md): plugins import `Plugin` from
`core/plugin.py`, it's implemented in `core/compat/plugin.py`. Its classes keep the module name `core.plugin`, by which
jsonpickle refers to them in the plugins' state. It's deprecated, new plugins use `smith_api` ([PLUGINS.md](PLUGINS.md)).

#### `core/files.py`

Writes files in one step, so that an interrupted write can't leave a partial file behind, and keeps copies of files that
couldn't be read.

#### `core/pluginloader.py`

Handles dynamic (at startup) loading of any plugins in the plugin folders: `plugins` next to `main.py`, then those given
with `--plugin-dir` or `NIO_SMITH_PLUGIN_DIRS`. Each subfolder with a file of the same name is a plugin, imported as
`plugins.<name>.<name>` from whichever folder it's in (the namespace package `plugins` searches all of them). The object
`plugin` of the module is a plugin of the new interface `smith_api` or of the old one (`core/compat/plugin.py`). A second plugin
of the same name in a later folder is skipped.
Holds a list of all loaded plugins and serves as interface between the bot and the plugins. Any execution of the
 plugins' `command`s, `timer`s or `hook`s should be done through the `main.py`s `plugin_loader`.  
It receives events as the types of `smith_api` (converted by the backend), finds the commands, handlers, buttons
and timers of the plugins they're for and runs them as background tasks, so that a long-running one doesn't delay the
processing of further events. Those of different plugins run concurrently, those of the same plugin one after another,
unless it's declared with `concurrent=True` (`smith_api`). It keeps an index of the commands of all plugins, built again
when plugins add or remove commands: a command several plugins have belongs to the first one loaded. Mistyped commands
are matched against the commands offered in the room only.
It sees plugins of both interfaces the same way, through `core/loadedplugin.py`.

#### `core/loadedplugin.py`

What the plugin loader knows about a loaded plugin, whichever interface it's written for (`LoadedPlugin`): its commands,
its handlers of an event, its buttons and timers, its state, and the rooms it's restricted to. Handlers are returned as
calls the loader runs. matrix-nio's room and event come along with each event (`Origin`), only for the old interface.

#### `core/smith_runtime.py`

Runs plugins written for the new plugin interface `smith_api` (`SmithPlugin`): reads their configuration from
`plugins/<name>/<name>.yaml` in the configuration folder into the dataclass they declare, creates the contexts of their handlers, parses the
arguments of commands from the handlers' signatures, and posts a `UserError` raised by a handler to the room. The last
runs of their timers and their dynamic registrations (`core/smith_registry.py`) are kept in
`plugins/<name>/<name>_state.json` as JSON. `PluginHost` adds the registrations to the services of `core/smith_host.py`. A state file of the old interface found
there, e.g. of a plugin that has been rewritten for `smith_api`, is moved to `<name>_state.json.old`.

#### `core/smith_registry.py`

The dynamic registrations of plugins written for `smith_api`: watches of events, buttons and dynamic commands, with their
handlers referred to by name and their context as JSON, so they're kept across restarts. Registrations whose handler a
plugin doesn't declare anymore are dropped when they're loaded.

#### `core/smith_data.py`

The data of plugins written for `smith_api`, kept as JSON in `plugins/<name>/<name>.json` with the version of its
format: reads it, converts data of earlier versions with the plugin's migrations (keeping a copy of the file), writes it
and keeps backups. Data stored by the old interface (jsonpickle) is read as version 1 and written as JSON afterwards.

#### `core/compat/legacy.py`

The adapter between the plugin loader and plugins of the old interface (`LegacyPlugin`): runs their commands, hooks,
buttons and timers with the nio-like client, rooms and events of `core/compat/client.py`. `PluginView` shows plugins of the new interface to
those of the old one, e.g. to help, as they know plugins.

#### `core/compat/client.py`

What plugins of the old interface get instead of matrix-nio's objects, built on the backend: `CompatClient` instead of
`AsyncClient` (rooms, profiles, members, sending, redacting, joining and leaving, returning nio-like responses),
`CompatRoom` instead of `MatrixRoom`, and events as nio's classes, parsed from the events of `smith_api`. They're built
from matrix-nio's classes if it's installed, otherwise from the stand-in, so `isinstance()` checks of plugins keep
working. On matrix-nio, what isn't offered falls back to its own client and rooms, with a warning once per plugin and
name, as it stops working with another client.

#### `core/compat/nio_standin.py`

A stand-in for matrix-nio, registered as `nio` before plugins are imported if matrix-nio isn't installed: the names
plugins of the old interface import, with matrix-nio's constructors and attributes. A plugin importing a name it doesn't
offer is skipped, the log names it.

#### `core/compat/deprecation.py`

Logs that a plugin uses the deprecated old interface when the plugin loader loads it, and each part of matrix-nio it
uses once (`from nio import ...`, `command.client`, hooks and timers, whose handlers get nio's objects), found in the
plugin's source, as the compatibility layer itself hands nio's objects around.

#### `core/compat/state.py`

Reads the state of the old interface (`<name>_state.json`, jsonpickle) for plugins rewritten for `smith_api`, without
importing the functions it refers to: their dynamic hooks, dynamic commands and timers, handed to their handlers declared
with `@plugin.on_old_state` when the bot starts. The state is set aside as `<name>_state.json.old` afterwards. For plugins
without such handlers it's set aside right away, with a warning if it held dynamic registrations they don't take over,
otherwise with an info line, as the last runs of static timers aren't worth one.

#### `core/powerlevels.py`

Determines the power level of users. matrix-nio doesn't know yet that the creators of version 12 rooms have an infinite
power level, so their creators are requested from the homeserver if needed. Remove it once matrix-nio supports this
([matrix-nio#546](https://github.com/matrix-nio/matrix-nio/pull/546)).

#### `core/roomcache.py`

Saves matrix-nio's in-memory room state (`client.rooms`) and the matching sync token to
`<store_filepath>/room_state.json` after each sync that changed something, and restores it on startup.
Without it, the bot has to request the full state of all rooms from the homeserver on every start.
If the file is missing, corrupt or from a different matrix-nio version, the bot falls back to a full state sync.

#### `core/smith_host.py`

The services `smith_api` offers plugins, built on the backend (`BackendHost`): sending, editing, redacting, reacting,
reading messages, names and power levels.

#### `core/roommap.py`

Knows which rooms have been replaced by which, to translate old room ids in plugin configurations.

#### `core/roomupgrade.py`

Follows room upgrades: joins the replacement, verifies that settings may be moved to it, moves them and posts a notice
listing necessary manual changes. Known upgrades are saved in `<store_filepath>/room_upgrades.json`.

#### `core/roomsummary.py`

Requests the number of members of a room the bot isn't in, to check invites to direct chats.

#### `core/verification.py`

Lets users verify the bot by comparing emoji, as clients offer it in direct chats (verification by room events, which
matrix-nio doesn't support). Requests in rooms with other members and those sent as to-device messages, e.g. from a
client's device list, are refused. The bot posts the emoji it calculated and confirms the match from its side, the user
compares them with their client. Clients may still start the verification in the old room of an upgraded direct chat,
so the emoji are also posted in its replacement.

#### `core/paths.py`

Where the bot and its plugins keep their files: the configuration folder (`config.yaml`, `plugins/<name>/<name>.yaml`)
and the data folder (the store, the log file, `plugins/<name>/` with the plugins' data, state and other files), set by
`--config-dir`/`--data-dir` or `NIO_SMITH_CONFIG_DIR`/`NIO_SMITH_DATA_DIR`, the working directory by default. Files of
plugins not found there are read from their old places, `plugins/<name>/` in the working directory or next to the
plugin's code, with a warning.

#### `core/scheduler.py`

Runs the timers and scheduled calls of the plugins of both interfaces. Each has its next run time, computed from its last
run: intervals add to it, daily and weekly timers take the next matching time in the bot's time zone (option
`timezone`). A timer that was due while the bot was down runs once after the start. The scheduler sleeps until the next
run time, and is woken up after each handler of a plugin, which may have changed its timers. Every 30 seconds, it also
removes the expired hooks and watches of the plugins.

#### `core/timer.py`
The timers of the old plugin interface, as `core/compat/plugin.py` keeps them in the plugins' state.


#### `smith_api/`

The new plugin interface, independent of matrix-nio and the core, which implement the services it offers
(`smith_api/host.py`):

- `smith_api/plugin.py`: `Plugin` and its declarations: `command`, `on` (`Message`, `Reaction`, `Edit`), `every`,
  `daily(at=)`, `weekly(on=, at=)`, `handler` (for dynamic registrations), `migration`, `on_start`, `on_stop`,
  `on_room_upgrade`, `on_old_state`; `resource()` for files shipped with the plugin
- `smith_api/context.py`: what handlers get: `CommandContext`, `EventContext`, `TimerContext`, `ButtonContext`, with
  `reply()`, `send()`, `watch()`, the room, the sender, the plugin's configuration, its data, its dynamic commands and
  its scheduled calls (`ctx.schedule`), its folder for other files (`ctx.files`), finding users (`ctx.users`), the
  bot's rooms and plugins (`ctx.bot`), servers (`ctx.federation`), images, notices kept in step with keys
  (`ctx.notices()`), and the privileged services (leaving rooms, requesting room upgrades)
- `smith_api/data.py`: the plugin's data (`ctx.data`), values stored under keys as JSON, with transactions
- `smith_api/types.py`: rooms, users, members, profiles, events, sent messages (which offer buttons), notice sets, and
  plugins and commands as help shows them
- `smith_api/arguments.py`: arguments of commands, parsed from the handler's signature (users and rooms looked up), and
  their usage line
- `smith_api/config.py`: typed configuration, a dataclass the plugin declares, read from `plugins/<name>/<name>.yaml`,
  with `item(old_names=)` for renamed items
- `smith_api/oldstate.py`: the dynamic registrations of the old interface (`OldState`), handed to `on_old_state` handlers
- `smith_api/errors.py`: `UserError` for messages to users, errors of requests to the homeserver, `PrivilegeError`
- `smith_api/testing.py`: `FakeBot`, running a plugin's handlers without a homeserver, e.g. in unit tests

#### `rust/`

The Python module `smith_matrix` on matrix-sdk, built with maturin (`maturin develop -m rust/Cargo.toml`), which
`core/rust_backend.py` builds on. `src/client.rs` offers the client's operations: opening the SQLite store in
`<store_filepath>/rust/` (encrypted with `storage.store_passphrase`) and restoring the session (`session.json`, a
password login's or an OAuth 2.0 login's, whose refreshed tokens the SDK saves there), login with a password or with a
device code (MSC4341, registering the bot as a client of the OAuth 2.0 server, `oauth_client.json`), syncs returning
the events with how the bot can trust their senders and the rooms that changed, sending, reading, membership, and the
bot's cross-signing, recovery and key backup. Requests the SDK has no method for, e.g. room summaries, are sent
directly with the bot's access token. `src/verification.rs` answers emoji verification requests in direct chats and
refuses others, reporting each step to Python. `src/logging.rs` queues the log records of the SDK for Python, so that
nothing calls into Python from the SDK's threads. `src/convert.rs` turns JSON into Python objects, and failed requests
into `smith_matrix.RequestError` (`ConnectionError` if the homeserver couldn't be reached) with the HTTP status, the
Matrix error code and how long to wait if rate-limited. `vendor/matrix-sdk/` is matrix-sdk with a patch
(`vendor/matrix-sdk.patch`) encrypting reactions, which matrix-sdk sends unencrypted, and
adding a setting to stop uploads to the key backup, used instead of the release on
crates.io; `vendor/README.md` says how to check and re-apply it with each new release of matrix-sdk.

#### `tools/release.py`
Helps preparing a release: sets the version in `pyproject.toml`, `rust/Cargo.toml`, `rust/Cargo.lock`,
`requirements.txt` (the URL of the wheel) and `docs/SETUP.md`, builds the wheel of `smith_matrix` for Linux x86_64 with
maturin in its container under Podman, sets its checksum in `requirements.txt`, and attaches it to the release on code.pack.rocks.

#### `tools/msc_table.py`
Generates [MSCs.md](MSCs.md), the accepted MSCs with their relevance for the bot and its support, from the list of
accepted MSCs on GitHub and the classification kept in the script. Lists newly accepted MSCs that haven't been reviewed
yet.
