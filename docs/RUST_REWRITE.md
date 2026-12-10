Rewriting the core in Rust
===

Plan for replacing matrix-nio with the official Matrix Rust SDK, developed on the `rust-rewrite` branch. Nothing of it
is implemented yet.

## Goals

- Run on a well-maintained Matrix SDK: matrix-nio implements none of Matrix 2.0, and the bot needs workarounds for
  cross-signing, in-room verification, room summaries, room version 12 and bugs in its device store.
- Keep the plugin interface: every plugin, bundled or not, keeps working without changes.
- Make the plugin interface independent of the SDK: everything plugins get from matrix-nio directly is deprecated, and the
  plugin interface offers its own replacement.
- Switch existing installations without breaking the bot's encryption: users don't have to verify it again, and its
  rooms stay as they are.

## Architecture

**SDK:** the [matrix-sdk](https://crates.io/crates/matrix-sdk) crate of
[matrix-rust-sdk](https://github.com/matrix-org/matrix-rust-sdk), maintained by Element, used directly from Rust, with
the features `e2e-encryption`, `sqlite` and `rustls-tls`. Its version is pinned exactly, as it's pre-1.0 and changes its
API with most releases.

**Python stays the host.** The Matrix layer becomes a Python extension module written in Rust (`smith_matrix`, built with
[PyO3](https://pyo3.rs) and [maturin](https://www.maturin.rs)). `main.py`, the plugin loader, the plugin interface and
all plugins stay Python. Async calls are bridged between asyncio and tokio with
[pyo3-async-runtimes](https://docs.rs/pyo3-async-runtimes): the Rust side runs the sync loop and requests on tokio
threads and hands events to the asyncio loop, plugins `await` Rust calls like any other coroutine.

Rejected alternatives:
- **A Rust program embedding Python:** the binary would only run with the Python version it was built for, plugins'
  dependencies would still need a Python environment, and debugging plugins would get harder. It gains nothing over an
  extension module.
- **A Go core with mautrix-go:** Go can't embed Python in a maintainable way, so plugins would run in a separate process
  with the room state mirrored over a socket, and mautrix-go's pure-Go encryption (goolm) isn't production-ready yet.
- **matrix-sdk-python:** a third-party wrapper of matrix-sdk-ffi with a single maintainer. matrix-sdk-ffi is made for
  client apps and lacks what a bot needs (raw and custom events, state access, verification without a user interface).
- **mautrix-python:** its encryption still relies on libolm, which is deprecated.

The extension module is built with PyO3's stable ABI for Python 3.13 (`abi3-py313`): one wheel per platform works with
every Python version from 3.13 on.

## Components

### Rewritten in Rust (`rust/`, Python module `smith_matrix`)

| Component | Replaces | Notes |
|---|---|---|
| Client: login, session restore, sync loop | nio's `AsyncClient`, parts of `main.py` | classic `/sync`; Sliding Sync can follow later |
| Room state | `core/roomcache.py`, nio's in-memory rooms | the SDK stores state in SQLite, so it survives restarts |
| Event conversion | nio's event classes | events reach Python as `core.types.Event` (see below), with their full JSON |
| Sending: messages, edits, reactions, redactions, images | the `room_send`/`room_redact`/upload parts of `core/chat_functions.py` | content is built in Python and sent as raw JSON, so custom fields (`m.url_previews`, mentions) stay possible |
| Joining, leaving, forgetting rooms, invites | `core/membership.py` | the SDK retries rate-limited requests |
| Room summaries | `core/roomsummary.py` | the SDK's room preview |
| Power levels | `core/powerlevels.py` | the SDK knows room version 12's creators |
| Cross-signing | `core/crosssigning.py`, pycryptodome | the SDK's cross-signing; existing keys are imported on the first start |
| Excluding insecure devices | `core/devicetrust.py` | the SDK's identity-based room key sharing, set by `exclude_insecure_devices` |
| Emoji verification | `core/verification.py` | rebuilt on the SDK's verification: only in direct chats, the bot posts its emoji and confirms from its side |
| Workarounds | `core/niofixes.py`, `core/devicestore.py` | dropped |
| Errors | nio's response and error classes | `MatrixRequestError` with HTTP status, `errcode` and message, `MatrixConnectionError` |
| Logging | nio's loggers | the SDK's `tracing` output goes to Python's `logging` (pyo3-log), its routine lines at DEBUG |
| Migration from matrix-nio | | see [Migration](#migration) |

### Adapted in Python

| Component | Change |
|---|---|
| `main.py` | starts the Rust client instead of nio's, otherwise unchanged |
| `core/callbacks.py` | receives `core.types.Event` objects from the Rust client, dispatching to commands and hooks stays as it is |
| `core/bot_commands.py` | `Command` gets `room_id`, `sender`, `event_id` and `message` (see below) |
| `core/plugin.py` | the interface extensions and deprecations below, sending goes through the Rust client |
| `core/pluginloader.py` | calls hooks and timers with or without a client, depending on their signature |
| `core/timer.py` | same |
| `core/chat_functions.py` | keeps building message content (Markdown, HTML, mentions, link previews), sends through the Rust client |
| `core/roomupgrade.py` | the Rust client reports tombstones and joins the replacement room, checking the upgrade's legitimacy and moving plugin data stays Python |
| `core/config.py` | new options (see [Configuration](#configuration)), nio's log filtering is replaced |

### Unchanged

`core/blurhash.py`, `core/errors.py`, `core/fuzzy.py`, `core/roommap.py`, `core/version.py`, plugin data storage and
configuration, and all plugins.

### New in Python

- `core/types.py`: the SDK-independent types of the plugin interface (`Room`, `Member`, `Event`, `Profile`, errors).
- `core/compat/`: the deprecated nio interface, rebuilt on these types (see [Compatibility](#compatibility)).

## Plugin interface

### What plugins use from matrix-nio today

Taken from the bundled plugins:

| Use | Where |
|---|---|
| `command.client` (`AsyncClient`), passed on to `Plugin` helpers | nearly all plugins |
| `command.room` (`MatrixRoom`): `room_id`, `display_name`, `user_name()` | nearly all plugins, cashup, sample |
| `command.event` (`RoomMessageText`): `sender`, `event_id`, `body` | dates, quote, rss, uptimerobot, cashup, sample |
| `client.rooms`: checking whether the bot is in a room, listing rooms | federation_status, manage_bot, quote, rss, uptimerobot |
| `client.user_id`, `client.user` | federation_status, manage_bot |
| `client.joined_members()` | dates |
| `client.get_profile()` with `ProfileGetResponse`/`ProfileGetError` and the HTTP status | federation_status |
| `client.room_forget()` | manage_bot |
| `MatrixRoom`: `member_count`, `users`, `invited_users`, `is_group`, `room_version` | manage_bot |
| `RoomMember`: `display_name`, as returned by `is_user_in_room()` | meter |
| Hook events: `event.body`, `formatted_body`, `sender`, `source`, `key` (reactions) | dates, friendly_frontends, quote, sample, songlinks, translate, xkcd, youtube |
| Hook and timer signatures with `client` as first argument | all plugins with hooks or timers |
| `from nio import ...`, mostly for type hints | 14 plugins |

Plugins in their own repositories may use more, e.g. `client.room_get_event()`: the compatibility layer covers the
`AsyncClient` methods listed under [Compatibility](#compatibility).

### Extensions

New types in `core/types.py`, implemented by the Rust module:

```python
class Room:
    room_id: str
    name: str                    # display name, as computed by the SDK
    version: str                 # room version
    member_count: int            # joined members
    is_direct: bool              # a direct chat: m.direct, or two members without a name
    encrypted: bool

class Member:
    user_id: str
    display_name: str | None
    membership: str              # "join" or "invite"
    power_level: int

class Event:
    event_id: str
    room_id: str
    sender: str
    type: str                    # e.g. "m.room.message", "m.reaction"
    timestamp: int               # origin_server_ts, in milliseconds
    content: dict                # decrypted content
    source: dict                 # the whole event
    # shortcuts, None if the event doesn't have them
    body: str | None
    formatted_body: str | None
    relates_to: dict | None      # content["m.relates_to"]
    reacts_to: str | None        # event id a reaction refers to
    reaction_key: str | None     # the reaction's emoji or text

class Profile:
    user_id: str
    display_name: str | None
    avatar_url: str | None

class MatrixRequestError(Exception):    # the homeserver answered with an error
    status: int
    errcode: str | None
    message: str

class MatrixConnectionError(Exception):  # the homeserver couldn't be reached or didn't answer in time
    ...
```

New methods and attributes of `Plugin`:

| New | Replaces |
|---|---|
| `plugin.bot_user_id: str` | `client.user_id`, `client.user` |
| `plugin.bot_server_name: str` | splitting `client.user_id` |
| `plugin.get_rooms() -> list[Room]` | `client.rooms.values()` |
| `plugin.get_room(room_id) -> Room \| None` | `client.rooms.get(room_id)`, `command.room` |
| `plugin.is_in_room(room_id) -> bool` | `room_id in client.rooms` |
| `await plugin.get_members(room_id, invited=False) -> list[Member]` | `client.joined_members()`, `room.users`, `room.invited_users` |
| `await plugin.get_display_name(room_id, user_id) -> str \| None` | `room.user_name()` |
| `await plugin.get_profile(user_id) -> Profile` (raises `MatrixRequestError`, `MatrixConnectionError`) | `client.get_profile()`, `ProfileGetResponse`, `ProfileGetError` |
| `await plugin.get_event(room_id, event_id) -> Event` (raises the same) | `client.room_get_event()` |
| `await plugin.leave_room(room_id, forget=False) -> bool` | `client.room_leave()`, `client.room_forget()` |

New attributes of `Command`:

| New | Replaces |
|---|---|
| `command.room_id: str` | `command.room.room_id` |
| `command.sender: str` | `command.event.sender` |
| `command.event_id: str` | `command.event.event_id` |
| `command.message: Event` | `command.event` |

`Plugin` helpers no longer need a client. Every helper taking a `client` as its first argument also accepts being called
without it, distinguished by the type of the first argument (room ids and event ids are strings, the client never is):

```python
await plugin.send_notice(command.client, command.room.room_id, "Hello, Gordon.")  # deprecated
await plugin.send_notice(command.room_id, "Hello, Gordon.")                       # new
```

This covers `send_message`, `send_notice`, `replace_notice`, `update_notices`, `replace_message`, `send_image`,
`redact_message`, `send_reaction`, `add_buttons`, `del_buttons`, `is_user_in_room`, `is_user_id_in_room`, `link_user`,
`link_user_by_id`, `get_mx_user_id`, `get_rooms_for_server`, `get_connected_servers` and `get_users_on_servers`.
`get_user_power_level(client, room, user_id)` becomes `get_user_power_level(room_id, user_id)`. `is_user_in_room()` and
`is_user_id_in_room()` return a `Member`, which still has nio's `RoomMember` attributes used by plugins.

Hooks and timers are called without a client if their method doesn't take one: the plugin loader checks the number of
parameters once, when the hook or timer is added.

```python
async def xkcd_react(client, room_id: str, event, context):  # deprecated
async def xkcd_react(room_id: str, event: Event, context):   # new

async def check_feeds(client):  # deprecated
async def check_feeds():        # new
```

### Deprecations

Deprecated, but working as before:

- `command.client`, `command.room`, `command.event`, `plugin.get_client()`
- passing a client to `Plugin` helpers, hooks and timers taking a client
- the objects plugins got from nio: `AsyncClient`, `MatrixRoom`, `RoomMember`, nio's events and responses
- `from nio import ...`

Each use of a deprecated part is logged once per plugin and part, as a warning naming the plugin, the file and line, and
the replacement. The deprecations get an entry in `docs/BREAKING.md`, and `docs/STRUCTURE.md` and the sample plugin
show the new interface. The compatibility layer is removed in a later release, announced in `docs/BREAKING.md` in
advance.

### Compatibility

`core/compat/` rebuilds the deprecated interface on the new types, so it works without matrix-nio installed:

- `CompatClient`: `rooms` (a read-only mapping of room ids to `CompatRoom`), `user_id`, `user`, `device_id`,
  `joined_members()`, `get_profile()`, `room_get_event()`, `room_leave()`, `room_forget()`, `room_send()`,
  `room_redact()`, returning nio-like responses (`ProfileGetResponse`/`ProfileGetError` with `transport_response.status`,
  `JoinedMembersResponse` with `members`, `RoomSendResponse`, ...).
- `CompatRoom`: `Room` with nio's names: `display_name`, `room_version`, `users`, `invited_users`, `user_name()`,
  `is_group`, `member_count`.
- Compat events: `Event` with nio's classes and attributes (`RoomMessageText`, `RoomMessageNotice`, `ReactionEvent` with
  `key`, `UnknownEvent`, ...), so `isinstance()` checks keep working.
- A module registered as `nio` in `sys.modules` before plugins are loaded, offering the names plugins import. Importing
  it logs the deprecation warning. Names it doesn't offer make the plugin fail to load with a message naming them.

### Bundled plugins

The bundled plugins move to the new interface, plugin by plugin, so the bot logs no deprecation warnings with them.
translate and cashup are deprecated themselves: they keep running on the compatibility layer without further changes.

## Migration

The bot moves its matrix-nio device to the Rust client on its first start with the Rust client, without the admin's help,
and only once:

1. The bot's matrix-nio store is read by the Python side while nio is still installed, or by a small reader for its
   SQLite file: the cross-signing private keys (`<store>/cross_signing.json`) and the room keys, exported in the
   standard key export format.
2. The Rust client logs in with the configured password as a new device: matrix-nio stores its encryption state in a
   format the SDK can't import, so the device can't be kept.
3. It imports the cross-signing keys and signs the new device with them. Users who verified the bot keep trusting it,
   as they verified its master key, not its device.
4. It imports the room keys, so the bot can still read encrypted messages sent before the switch (needed e.g. for
   replies to older messages).
5. It logs out the old device and marks the store as migrated. The old store stays untouched, so the bot can go back to
   an earlier version, which logs in as yet another device.

If the bot backs up its keys already (see [Key backup on matrix-nio](#key-backup-on-matrix-nio)), steps 1, 3 and 4 can
be done with the recovery key instead: the Rust client reads the cross-signing keys and the backup key from secret
storage and downloads the room keys from the backup. This is the fallback if the room keys can't be exported from
matrix-nio's store, and the only way if the store is lost.

## Key backup on matrix-nio

Optional, independent of Rust and worthwhile on its own: the bot backs up its keys on the server while it still runs on
matrix-nio, which doesn't support either of the following.

- **Recovery key:** created by the bot on its first start with this feature, written to `<store>/recovery_key` and logged
  once with the advice to keep a copy outside the store. `matrix.recovery_key` in the config takes precedence, e.g.
  after the store was lost.
- **Secret storage** ([`m.secret_storage.v1.aes-hmac-sha2`](https://spec.matrix.org/latest/client-server-api/#secret-storage)):
  the cross-signing private keys (`m.cross_signing.master`, `.self_signing`, `.user_signing`) and the backup key
  (`m.megolm_backup.v1`), encrypted with the recovery key and stored in the bot's account data.
- **Server-side key backup**
  ([`m.megolm_backup.v1.curve25519-aes-sha2`](https://spec.matrix.org/latest/client-server-api/#server-side-key-backups)):
  the bot creates a backup version signed by its device and master key, and uploads every room key it receives after
  the sync that brought it. Which keys are backed up is kept next to matrix-nio's store, as matrix-nio's store doesn't
  track it. Keys received before the feature is turned on are uploaded once, on its first start.
- **Encryption:** with pycryptodome (AES-CTR, HMAC-SHA-256, HKDF, Curve25519), which the core already requires for
  cross-signing, or vodozemac where it offers the primitives.
- Restoring from the backup is left to the Rust client: on matrix-nio, the bot only uploads.

This gives the migration a second way that doesn't depend on reading matrix-nio's store, protects the bot's keys and
encrypted history against losing the store, and covers the key backup with a recovery key that Matrix 2.0 clients
expect. Once the bot runs on the Rust client, the SDK continues the same backup and secret storage by itself.

## Configuration

- `matrix.device_id` is replaced by the device the Rust client creates on its first start, kept in its store.
- `matrix.device_name` stays, its default changes from `nio-template` to `nio-smith`.
- `matrix.replace_cross_signing_keys` and `matrix.exclude_insecure_devices` keep their meaning.
- New, optional: `storage.store_passphrase`, encrypting the SDK's SQLite store.
- New, optional: `matrix.recovery_key`, the recovery key of secret storage and the key backup, if it isn't in the
  store (see [Key backup on matrix-nio](#key-backup-on-matrix-nio)).
- New, during the transition only: `matrix.backend: nio|rust`, see [Phases](#phases).

## What switching means for admins

- **Installation:** the bot needs the `smith_matrix` wheel for the installed version, installed with
  `pip install -r requirements.txt` from the package registry on code.pack.rocks. Prebuilt wheels are provided for Linux
  x86_64 and aarch64 (glibc 2.28 or later, which includes Debian 11 and newer) and macOS on Apple silicon. Other platforms
  (32-bit ARM, musl, Windows) build it from source, which needs a Rust toolchain from [rustup](https://rustup.rs), several
  GB of RAM and some minutes.
- **Deployments copying the checkout** (rsync, `git pull`) have to install the matching wheel in the bot's virtualenv as
  well, as its version is pinned to the bot's version.
- **Python** stays at 3.13 or later. matrix-nio, python-olm, vodozemac (Python) and pycryptodome are no longer needed by
  the core, plugins may still need aiohttp.
- **First start:** the bot logs in as a new device and logs out the old one. Its device list shows the new device,
  cross-signed by the bot, so clients show no warnings and nobody has to verify the bot again. The first start takes
  longer, as the Rust client syncs all rooms once.
- **Store:** the Rust client's state and encryption keys live in `<store>/rust/`, an SQLite database. The old store can
  be deleted once the bot runs fine, but keep it as long as going back to an earlier version might be necessary.
- **Going back** to an earlier version needs the old store: the bot logs in as yet another device.
- **Recovery key:** with key backup, the bot logs its recovery key once. Admins should keep a copy outside the store:
  with it, a bot whose store is lost keeps its identity and encrypted history.
- **Logs:** messages of the SDK appear in the bot's log with the module `matrix_sdk...` instead of `nio...`. Plugins
  using deprecated parts of the plugin interface log a warning once per part.
- **Plugins:** keep working. Plugins from other sources that use parts of matrix-nio the compatibility layer doesn't
  offer fail to load, naming the missing parts.
- **Resources:** less CPU for encryption, faster restarts thanks to the persistent room state, a larger store on disk.
- **Service setup:** unchanged, the bot is still started with `python main.py`.
- **Later:** Matrix 2.0 features (OAuth login on homeservers using Matrix Authentication Service, Sliding Sync) become
  possible without further rewrites.

## Phases

1. **Spike (go/no-go):** a minimal Rust module, checking against the local Synapse of the test environment:
   - password login, session restore and classic sync
   - pyo3-async-runtimes under uvloop
   - sending raw content with custom fields, receiving custom and unknown events with their full JSON
   - importing existing cross-signing private keys into the SDK, and room keys exported from matrix-nio's store
   - recovering from secret storage and a key backup written by another client, e.g. Element, with a recovery key
   - in-room emoji verification started by matrix-js-sdk, in a direct chat only
   - identity-based key sharing matching `exclude_insecure_devices` (MSC4153)
   - power levels of room version 12, room previews
   - abi3 manylinux wheels built on the Forgejo runner
2. **Plugin interface:** `core/types.py`, the new `Plugin` and `Command` methods and the deprecations, implemented on
   matrix-nio first. This doesn't depend on Rust and could be merged to `master` early, so plugins can move to the new
   interface before the switch. Bundled plugins move to the new interface.
3. **Key backup on matrix-nio (optional):** recovery key, secret storage and key backup as described above. Doesn't depend
   on Rust and could be merged to `master` early as well; the earlier it's released, the more installations can use it
   for the migration.
4. **Backend boundary:** everything in the core that talks to matrix-nio goes behind one interface, implemented with
   matrix-nio.
5. **Rust module:** the components listed above, the migration, and the compatibility layer on the new types.
6. **Builds:** maturin builds in `.forgejo/workflows/`, wheels published to the package registry on code.pack.rocks,
   `docs/SETUP.md` updated.
7. **Tests:** `tests/release_tests.py` runs against both backends, plus a migration from a populated matrix-nio store,
   with and without key backup; `tests/testenv.py` builds the module with `maturin develop`; `docs/TESTING.md` updated.
8. **Releases:** one release with the Rust client optional (`matrix.backend: nio`, default), the next with it as the
   default, then matrix-nio is removed, each announced in `docs/BREAKING.md`.

## Open questions

- Are wheels for 32-bit ARM (e.g. older Raspberry Pis) or Windows needed?
- Should the old device be kept until the admin removes it, instead of being logged out?
- Does matrix-nio's key export work with its vodozemac-based store, or does the migration have to read the store itself?
  If neither works, key backup becomes required for the migration instead of optional.
- The project's name refers to matrix-nio: keep it?
