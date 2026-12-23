Rewriting the core in Rust
===

Plan for replacing matrix-nio with the official Matrix Rust SDK, developed on the `rust-rewrite` branch, which was
merged into `master` and removed on 2026-12-19. The spike
(phase 1) is done, see [Spike results](#spike-results). Phases 2 and 3 are done on `master`: the package `smith_api`, run by
the plugin loader directly, with the old interface running through an adapter (see [Plugin loader](#plugin-loader)), its
data, dynamic registrations, scheduler, plugin folders, lifecycle and configuration and data folders, documented in
`docs/PLUGINS.md`, and the bundled plugins rewritten for it, with the old interface deprecated. Phase 4, the key backup on
matrix-nio, and phase 5, the backend boundary, are done on `master` as well. Phases 6 to 8 followed on that branch, merged
into `master` together (see [Phases](#phases)): phase 6, the Rust module and the migration, phase 7, the builds, and
phase 8, the tests, are done. Phase 9, the releases, is completed by 1.0.0: v0.1.1 added matrix-rust-sdk as an optional
backend, v0.2.0 (2026-12-21) made it the default, v0.3.0 (2026-12-23) moved every bot to it, and 1.0.0 (2026-12-24)
removes matrix-nio and the old plugin interface. This document is kept as the record of the plan and its decisions, and
describes the bot as it was at the time. What 1.0.0 removes is listed in
[Removing matrix-nio and the old plugin interface (1.0.0)](#removing-matrix-nio-and-the-old-plugin-interface-100).

## Goals

- Run on a well-maintained Matrix SDK: matrix-nio implements none of Matrix 2.0, and the bot needs workarounds for
  cross-signing, in-room verification, room summaries, room version 12 and bugs in its device store.
- A new plugin interface (`smith_api`): typed, declarative and independent of the core and the SDK, covering everything
  plugins use today.
- Keep the current plugin interface working: every plugin, bundled or not, keeps working without changes, on a
  compatibility layer, until the old interface is removed in 1.0.0, together with matrix-nio (decided 2026-12-21).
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
| Client: login, session restore, sync loop | nio's `AsyncClient`, parts of `main.py` | classic `/sync`, driven by Python one sync at a time; Sliding Sync can follow later |
| Room state | `core/roomcache.py`, nio's in-memory rooms | the SDK stores state in SQLite, so it survives restarts; each sync returns the rooms that changed, kept in Python for the backend's synchronous methods |
| Event conversion | nio's event classes | events reach Python as dicts with their full JSON and how the bot can trust their sender, `core/events.py` turns them into the types of `smith_api` |
| Sending: messages, edits, reactions, redactions, images | the `room_send`/`room_redact`/upload parts of `core/chat_functions.py` | content is built in Python and sent as raw JSON, so custom fields (`m.url_previews`, mentions) stay possible |
| Joining, leaving, forgetting rooms, invites | `core/membership.py` | retried by Python while rate-limited, like sending (`core/ratelimit.py`) |
| Room summaries | `core/roomsummary.py` | requested directly: the SDK's room preview reads invited rooms from the invite's state |
| Power levels | `core/powerlevels.py` | the SDK knows room version 12's creators |
| Cross-signing | `core/crosssigning.py`, pycryptodome | the SDK's cross-signing; existing keys are imported on the first start |
| Excluding insecure devices | `core/devicetrust.py` | the SDK's identity-based room key sharing, set by `exclude_insecure_devices`; incoming events are decrypted from every device and dropped by their sender's verification state (see [Spike results](#spike-results)) |
| Emoji verification | `core/verification.py` | rebuilt on the SDK's verification: only in direct chats, the bot posts its emoji and confirms from its side; the bot queries the inviter's keys before joining a direct chat |
| Workarounds | `core/niofixes.py`, `core/devicestore.py` | dropped |
| Errors | nio's response and error classes | `MatrixRequestError` with HTTP status, `errcode` and message, `MatrixConnectionError` |
| Logging | nio's loggers | the SDK's `tracing` output goes to Python's `logging` through a queue Python reads, its routine lines at DEBUG |
| Migration from matrix-nio | | see [Migration](#migration) |

### Adapted in Python

| Component | Change |
|---|---|
| `main.py` | creates the backend chosen by `matrix.backend` and opens it before loading the plugins |
| `core/callbacks.py` | receives the types of `smith_api` from either backend (done in phase 5) |
| `core/bot_commands.py`, `core/plugin.py` | move to `core/compat/` as the old interface, rebuilt on `smith_api` |
| `core/pluginloader.py` | loads plugins of both interfaces from all plugin folders, reads the declarations of new ones, runs handlers with their contexts, see [Plugin loader](#plugin-loader) |
| `core/timer.py` | rewritten as a scheduler: runs the timers of both interfaces at computed times, persists scheduled calls as data, see [Timers](#timers) |
| `core/chat_functions.py` | keeps building message content (Markdown, HTML, mentions, link previews), sends through `smith_matrix` |
| `core/roomupgrade.py` | `smith_matrix` reports tombstones and joins the replacement room, checking the upgrade's legitimacy and moving plugin data stays Python |
| `core/config.py` | new options (see [Configuration](#configuration)), nio's log filtering is replaced |

### Unchanged

`core/blurhash.py`, `core/errors.py`, `core/fuzzy.py`, `core/roommap.py`, `core/version.py`, plugin data storage and
configuration, and all plugins.

### New in Python

- `smith_api/`: the new plugin interface (see [Plugin interface](#plugin-interface)), implemented by the core.
- `core/compat/`: the old plugin interface and the parts of matrix-nio plugins use, rebuilt on `smith_api` (see
  [Compatibility](#compatibility)).
- `docs/PLUGINS.md`: the guide to the new interface.

## Plugin interface

The plugin interface is rewritten from scratch as `smith_api`, a package of its own with a typed, declarative API that
doesn't expose the core or the SDK. The current interface (`core.plugin.Plugin`, `Command`, and everything plugins get
from matrix-nio) keeps working unchanged, rebuilt on top of the new one, and is deprecated as a whole.

### What plugins use today

Taken from the bundled plugins (the number of uses where it matters).

**Setup:** a module-level `plugin = Plugin(name, category, description)` the loader finds by its name, commands, hooks
and timers registered at import time or in `setup()`.

| Area | Used today |
|---|---|
| Commands | `add_command(command, method, help_text, room_id, power_level, command_type)` (91), `del_command`, `PluginCommand` (help), `plugin.command_prefix` (4); commands restricted to rooms, requiring a power level, dynamic commands persisted across restarts, fuzzy matching of command names |
| The command | `command.args` (171), `command.room` (103), `command.client` (66), `command.event` (27), `command.command`, `command.power_level`, `command.plugin_loader` (help: `get_plugins()`, `get_plugin_by_name()`; manage_bot: `room_upgrader.request()`) |
| Replying and sending | `respond_notice` (159), `respond_message` (34), `send_notice` (18), `send_message` (7), with `expanded_message`, `delay`, `markdown_convert`, `link_previews`, `mention_room`, `mention_users`, `msgtype` |
| Changing messages | `replace_notice` (5), `replace_message` (4), `update_notices` (4, notices kept in step with a set of keys), `redact_message`, `send_reaction` (15), `send_image` (3) |
| Buttons | `add_buttons`, `del_buttons`, `get_buttons`, callbacks `(client, room_id, event_id, key, sender)` |
| Hooks | `add_hook` (18) for `m.room.message`, `m.reaction`, `m.replace` and other types, restricted to rooms or events, `hook_type="dynamic"` (17, persisted), expiring after a time or a number of messages, `set_hook_context` (9), `has_hook`, `del_hook` (14); callbacks `(client, room_id, event, context)` |
| Timers | `add_timer` (12) daily, weekly or at an interval from the config, `timer_type="dynamic"` (persisted), `has_timer_for_method`, `del_timer`; callbacks `(client)` |
| Room upgrades | `add_room_upgrade_handler` (7) with `(old_room_id, new_room_id)`, `core.roommap.resolve` |
| Users | `link_user_by_id` (5), `link_user` (3), `is_user_in_room` (4, fuzzy display name matching), `is_user_id_in_room`, `get_mx_user_id`, `get_user_power_level` |
| Federation | `get_connected_servers` (5), `get_users_on_servers` (4), `get_rooms_for_server` |
| Configuration | `add_config(item, default, is_required)` (64), `read_config` (97), `doc_url`, `config_items_filename`; values from `plugins/<name>/<name>.yaml` |
| Data | `store_data` (45), `read_data` (34), `clear_data` (4), `backup_data` (3), stored in `plugins/<name>/<name>.json` (jsonpickle), data formats versioned by the plugins themselves (dates, quote) |
| Other helpers | `fetch_image_from_url` (3), `is_ratelimited` (2), `get_client` (6), `core.chat_functions.get_new_content`/`get_replaced_event_id` (edits), `core.version.VERSION`, `core.membership.leave` |
| Behaviour | methods of one plugin run one after another, exceptions are logged without stopping the bot, errors are reported to users by each plugin itself |

**From matrix-nio directly:**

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
| Hook, timer and button signatures with `client` as first argument | all plugins with hooks, timers or buttons |
| `from nio import ...`, mostly for type hints | 14 plugins |

Plugins in their own repositories may use more, e.g. `client.room_get_event()`: the compatibility layer covers the
`AsyncClient` methods listed under [Compatibility](#compatibility).

### Principles of the new interface

- **Declarative:** commands, hooks, timers and handlers are declared with decorators next to the code they run; the plugin
  loader reads the declarations instead of plugins calling into it at import time.
- **Context objects:** every handler gets one typed context (`ctx`) offering what it may use: the room, the sender, the
  event, replying, and the bot's services. Nothing of the core or the SDK is reachable from it.
- **Typed values:** rooms, users, events and sent messages are immutable dataclasses or handles with methods, not
  dictionaries or SDK objects. Plugins can be type-checked (`mypy`, PyCharm).
- **Commands declare their arguments:** parsed and checked from the handler's signature, with usage lines and help
  generated from it.
- **Typed configuration and data:** a plugin declares its configuration as a dataclass, validated on start; its data
  lives in a JSON store with schema versions and declared migrations, no jsonpickle.
- **Dynamic registrations are data:** reactions to watch, timers set by users and buttons refer to declared handlers by
  name and carry JSON-serialisable context, so the core persists them without pickling functions.
- **Errors for users are exceptions:** `UserError("…")` raised in a handler is shown to the user as a notice, anything
  else is logged and answered with a generic message.
- **Testable:** `smith_api.testing` runs handlers against a fake bot, without a homeserver.
- **Stable and versioned:** `smith_api` is the only public surface. Its version is checked against what a plugin
  declares (`api="1"`), and changes follow deprecation rules.

### The new interface

```python
from dataclasses import dataclass, field
from datetime import timedelta

from smith_api import Plugin, CommandContext, EventContext, TimerContext, ButtonContext, Message, Reaction, Edit, UserError


@dataclass
class Config:
    check_interval: float = field(default=10, metadata={"help": "minutes between checks", "min": 1})
    power_level: int = 50
    room_list: list[str] = field(default_factory=list)


plugin = Plugin(
    "rss",
    category="News",
    description="Posts new items of RSS feeds",
    config=Config,
    data_version=2,
)


@plugin.command("rss_add", power_level=lambda config: config.power_level)
async def rss_add(ctx: CommandContext, url: str, label: str = ""):
    """subscribe this room to a feed"""
    if not url.startswith("http"):
        raise UserError("That's not a URL, Doc.")
    feeds = await ctx.data.get("feeds", {})
    feeds.setdefault(ctx.room.id, []).append({"url": url, "label": label, "added_by": ctx.sender.id})
    await ctx.data.set("feeds", feeds)
    await ctx.reply(f"Subscribed to {url}.")


@plugin.every(lambda config: timedelta(minutes=config.check_interval))
async def check_feeds(ctx: TimerContext):
    for room_id in ctx.config.room_list:
        if ctx.bot.is_in_room(room_id):
            await ctx.send(room_id, "Great Scott, a new item!")


@plugin.on(Message, rooms=lambda config: config.room_list)
async def links(ctx: EventContext[Message]):
    if "youtube.com" in ctx.event.body:
        sent = await ctx.reply("Here's a friendlier frontend: …")
        await sent.add_buttons({"🗑️": remove})
        ctx.watch(Edit, of=ctx.event, handler=links_edited, expires=timedelta(hours=1), context={"reply": sent.id})


@plugin.handler
async def links_edited(ctx: EventContext[Edit]):
    await ctx.room.message(ctx.context["reply"]).edit("Here's the updated one: …")


@plugin.handler
async def remove(ctx: ButtonContext):
    await ctx.message.redact()


@plugin.migration(from_version=1)
def split_by_room(data: dict) -> dict:
    return {"feeds": {room: feeds for room, feeds in data.items()}}
```

**Declarations** (decorators on the `Plugin` object):

| Declaration | For |
|---|---|
| `@plugin.command(name, power_level=, rooms=, aliases=, hidden=)` | a command; arguments from the signature (`str`, `int`, `float`, `bool`, `User`, `Room`, `*rest`), help text from the docstring, values may be read from the configuration (`lambda config: …`) |
| `@plugin.on(EventType, rooms=, senders=, relates_to=)` | events: `Message`, `Notice`, `Edit`, `Reaction`, `Redaction`, `Membership`, `RoomEvent` (any type, by `type=`) |
| `@plugin.every(interval)`, `@plugin.daily(at=)`, `@plugin.weekly(on=, at=)` | timers |
| `@plugin.handler` | a handler dynamic registrations refer to (watches, scheduled calls, buttons, dynamic commands) |
| `@plugin.on_room_upgrade` | `(ctx, old_room_id, new_room_id)` after the core moved its own references |
| `@plugin.on_start`, `@plugin.on_stop` | lifecycle, e.g. opening and closing sessions to external services |
| `@plugin.migration(from_version=)` | converting stored data to the next `data_version`, run once with a backup kept |
| `Plugin(..., concurrent=True)` | opting out of running one handler of the plugin at a time |

**Contexts:** `CommandContext`, `EventContext[T]`, `TimerContext`, `ButtonContext`, `UpgradeContext`, all sharing:

| Member | Replaces |
|---|---|
| `ctx.room: Room` with `id`, `name`, `version`, `is_direct`, `encrypted`, `await members()`, `await member(user_id)`, `await power_level(user_id)`, `message(event_id)` | `command.room`, `MatrixRoom`, `get_user_power_level`, `is_user_id_in_room` |
| `ctx.sender: User` with `id`, `server`, `await display_name()`, `link()`, `mention()` | `command.event.sender`, `link_user_by_id` |
| `ctx.event` (event contexts): `Message`, `Edit`, `Reaction`, ... with typed fields (`body`, `formatted_body`, `key`, `relates_to`, `new_content`, `replaces`) and `content`/`source` for everything else | nio events, `get_new_content`, `get_replaced_event_id` |
| `ctx.args`, `ctx.command` (command contexts, raw) | `command.args`, `command.command` |
| `await ctx.reply(text, notice=True, markdown=True, expanded=, link_previews=, mention_room=, mentions=, delay=) -> SentMessage` | `respond_notice`, `respond_message` |
| `await ctx.send(room_id, text, …) -> SentMessage` | `send_notice`, `send_message` |
| `SentMessage` with `id`, `await edit(text)`, `await redact(reason)`, `await react(key)`, `await add_buttons({key: handler})`, `await remove_buttons(keys)` | `replace_notice`, `replace_message`, `redact_message`, `send_reaction`, `add_buttons`, `del_buttons`, `get_buttons` |
| `ctx.notices(keys, render) -> NoticeSet` | `update_notices` |
| `await ctx.send_image(room_id, image, caption=)`, `await ctx.fetch_image(url)` | `send_image`, `fetch_image_from_url` |
| `ctx.watch(EventType, of=, rooms=, handler=, expires=, max_messages=, context=)`, `ctx.unwatch(...)`, `ctx.watching(...)` | dynamic hooks, `set_hook_context`, `has_hook`, `del_hook` |
| `ctx.schedule.at(when, handler, context=)`, `.every(interval, handler)`, `.cancel(handler)`, `.scheduled(handler)` | dynamic timers, `has_timer_for_method`, `del_timer` |
| `ctx.commands.add(name, handler, …)`, `.remove(name)` | dynamic commands, `del_command` |
| `ctx.users.find(room_id, name, strictness=, fuzziness=) -> Member | None`, `await ctx.users.profile(user_id)` | `is_user_in_room`, `get_mx_user_id`, `link_user`, `client.get_profile()` |
| `ctx.bot`: `user_id`, `server_name`, `command_prefix`, `version`, `rooms()`, `is_in_room(room_id)`, `rate_limited`, `plugins()` (name, category, description, commands, documentation, read-only) | `client.user_id`, `client.rooms`, `command_prefix`, `VERSION`, `is_ratelimited`, `command.plugin_loader` |
| `ctx.federation`: `servers(room_ids)`, `users_on(servers, room_ids)`, `rooms_on(server)` | `get_connected_servers`, `get_users_on_servers`, `get_rooms_for_server` |
| `await ctx.leave_room(room_id, forget=)`, `await ctx.request_room_upgrade(old, new)`, `ctx.resolve_room(room_id)` (manage_bot, admin rights declared with `Plugin(..., privileged=True)`) | `core.membership.leave`, `client.room_forget()`, `room_upgrader.request()`, `roommap.resolve` |
| `ctx.config` (the plugin's `Config` instance), `ctx.documentation` | `read_config`, `add_config`, `doc_url` |
| `ctx.data`: `await get(key, default)`, `await set(key, value)`, `await delete(key)`, `await backup()`, `transaction()` | `read_data`, `store_data`, `clear_data`, `backup_data` |
| `ctx.context` (dynamic registrations), `ctx.log` (the plugin's logger) | hook contexts |
| errors: `UserError`, `MatrixRequestError` (status, errcode), `MatrixConnectionError` | per-plugin error notices, nio responses |

### Where plugins keep their files

Each plugin keeps its own folder, with its configuration and data side by side, but in two places apart from its code,
so the bot can run in a container with its code in the image and its configuration and data in volumes:

```
code (read-only, e.g. the image)   configuration (/config, may be read-only)   data (/data, writable)
plugins/rss/                       config.yaml                                 store/
  rss.py                           plugins/rss/                                bot.log
  rss.sample.yaml                    rss.yaml                                  plugins/rss/
  README.md                                                                      rss.json
                                                                                 rss_state.json
                                                                                 (files the plugin writes)
```

- **Configuration folder:** the bot's `config.yaml` and `plugins/<name>/<name>.yaml`. The bot never writes there, so it
  can be mounted read-only.
- **Data folder:** the store, the log file, and `plugins/<name>/` with the plugin's data (`<name>.json`), the state of its
  dynamic registrations (`<name>_state.json`) and any other files it writes. Relative paths in `config.yaml`
  (`storage.store_filepath`, `logging.file_logging.filepath`) are resolved against it.
- **Plugin folders:** `plugins/` next to the bot (the bundled plugins, in the image), plus further folders for plugins
  from other sources (e.g. `/plugins`, mounted read-only), set by `--plugin-dir` (repeatable) or `NIO_SMITH_PLUGIN_DIRS`
  (folders separated by `:`), searched in the order given after `plugins/`. The plugin folder given as the second
  argument of `main.py` keeps working as one more of them (done: it no longer replaces `plugins/`, an entry in
  `docs/BREAKING.md`). The bot never writes to plugin folders, see
  [Plugin loader](#plugin-loader) for how plugins are found in them.
- **Set by** `--config-dir`/`--data-dir` or `NIO_SMITH_CONFIG_DIR`/`NIO_SMITH_DATA_DIR`. Both default to the working
  directory, where the files are today (also in the test environment, which runs the bot from its own folder): today's
  layout, so existing installations don't move a file. The config file given as the first argument of `main.py` keeps
  working, and sets the configuration folder to its own. Done: `core/paths.py`.
- **Moving to separate folders:** if a plugin's configuration or data isn't found in the new folder but in its old place
  next to the code (or `plugins/<name>/` in the working directory), it's read from there with a warning naming the file
  and where it belongs.
- **Container:** two volumes, e.g. `-v ./config:/config:ro -v ./data:/data` with `NIO_SMITH_CONFIG_DIR=/config` and
  `NIO_SMITH_DATA_DIR=/data` set in the image, and a third, optional one for plugins that aren't bundled,
  `-v ./plugins:/plugins:ro` with `NIO_SMITH_PLUGIN_DIRS=/plugins`. Such a plugin's code is in `/plugins/<name>/`, its
  configuration in `/config/plugins/<name>/` and its data in `/data/plugins/<name>/`, just like a bundled one's. An image
  itself isn't part of this plan, the layout only makes it possible.

Plugins never build paths themselves, the core resolves them:

- `ctx.config`: read from `<config>/plugins/<name>/<name>.yaml` into the plugin's `Config`, unknown or missing required
  items are reported on start as today.
- `ctx.data`: `<data>/plugins/<name>/<name>.json`, plain JSON as written by dates and quote already; jsonpickle data of
  plugins that haven't been converted is read once and converted by the plugin's migration.
- `ctx.files`: the plugin's folder in the data folder (a `pathlib.Path`, created on first use), for caches, downloads
  and other files the plugin writes.
- `plugin.resource(name)`: files shipped with the plugin, read-only, e.g. `spruchdb.txt` of spruch and `wissen.txt` of
  wissen, which read them next to their code today. Works the same if plugins are ever installed as packages.

The compatibility layer takes its paths (`config_items_filename`, the data and state files) from the same place, so old
plugins work with separate folders too, unless they write files next to their code: `docs/PLUGINS.md` points this out.

**Packaging:** `smith_api/` in the repository, importable by plugins only. The core implements its services, the Rust
module stays behind them. Plugins declare the interface version they use (`Plugin(..., api="1")`), the loader refuses
plugins requiring a newer one with a clear message.

### Deprecations

The current interface is deprecated as a whole once the new one is released, and keeps working until it's removed in
1.0.0, together with matrix-nio (decided 2026-12-21), announced in `docs/BREAKING.md`:

- `core.plugin.Plugin`, `PluginCommand`, `core.bot_commands.Command` and every method and attribute listed under
  [What plugins use today](#what-plugins-use-today)
- `core.chat_functions`, `core.membership`, `core.roommap`, `core.version` used by plugins
- everything from matrix-nio: `command.client`, `command.room`, `command.event`, `plugin.get_client()`, `AsyncClient`,
  `MatrixRoom`, `RoomMember`, nio's events and responses, `from nio import ...`

A plugin using the old interface is loaded with one warning naming the plugin, the interface and
`docs/PLUGINS.md` (new: the guide to the new interface, with a table from each old call to its replacement). Uses of
matrix-nio are logged once per plugin and part, as they would stop working first if the compatibility layer went
before the interface (both go in 1.0.0, see
[Removing matrix-nio and the old plugin interface](#removing-matrix-nio-and-the-old-plugin-interface-100)). The
deprecations get an entry in `docs/BREAKING.md`, and the sample plugin is rewritten for the new interface.

### Compatibility

`core/compat/` rebuilds the old interface on `smith_api`, so old plugins run unchanged and without matrix-nio installed:

- `Plugin` (old) registers its commands, hooks, timers, buttons and room upgrade handlers as declarations of a
  `smith_api` plugin, maps `add_config`/`read_config` to an untyped configuration and `store_data`/`read_data` to the
  data store (keeping jsonpickle for plugins that still store objects), and persists dynamic registrations as before.
- `Command` (old) wraps a `CommandContext`, its methods `respond_*`/`send_*`/... call the context's.
- `CompatClient`: `rooms` (a read-only mapping of room ids to `CompatRoom`), `user_id`, `user`, `device_id`,
  `joined_members()`, `get_profile()`, `room_get_event()`, `room_leave()`, `room_forget()`, `room_send()`,
  `room_redact()`, returning nio-like responses (`ProfileGetResponse`/`ProfileGetError` with `transport_response.status`,
  `JoinedMembersResponse` with `members`, `RoomSendResponse`, ...).
- `CompatRoom`: `Room` with nio's names: `display_name`, `room_version`, `users`, `invited_users`, `user_name()`,
  `is_group`, `member_count`.
- Compat events: `smith_api` events with nio's classes and attributes (`RoomMessageText`, `RoomMessageNotice`,
  `ReactionEvent` with `key`, `UnknownEvent`, ...), so `isinstance()` checks keep working.
- A module registered as `nio` in `sys.modules` before plugins are loaded, offering the names plugins import. Names it
  doesn't offer make the plugin fail to load with a message naming them.

Old and new plugins run side by side, so plugins can move one at a time.

### Plugin loader

**Done (phase 2):** the plugin loader sees plugins of both interfaces through one interface, `LoadedPlugin`
(`core/loadedplugin.py`): their commands, their handlers of an event, buttons, timers, state and the rooms they're
restricted to, with handlers returned as calls the loader runs under the plugin's lock. `core/smith_runtime.py` runs the
declarations of smith_api plugins, `core/compat/legacy.py` adapts plugins of the old interface, which still get
matrix-nio's room and event (`Origin`) that come along with each event, and shows smith_api plugins to them
(`PluginView`, e.g. for help). The callbacks convert events to `smith_api.types` once. The last runs of smith_api timers
are stored as JSON in `<name>_state.json`, a state file of the old interface found there is moved to
`<name>_state.json.old`, so a plugin rewritten for `smith_api` starts without the dynamic registrations of the old
interface, until they're migrated (phase 3).

**Done (phase 2), too:** the parts of `smith_api` that store something are built on `LoadedPlugin` directly, as JSON
without functions in it: `ctx.data` (`core/smith_data.py`), watches, buttons, dynamic commands and scheduled calls
(`core/smith_registry.py`). The old interface has moved to `core/compat/plugin.py`, `core/plugin.py` re-exports it and
its classes keep their module name in the jsonpickle state. Finding plugins, running handlers and the lifecycle below are
done as described, except that the scheduler starts with the first sync instead of in `start()`, as timers need the
client to be connected.

All of `smith_api` in the tables above is implemented on matrix-nio, plus `smith_api.testing.FakeBot`. Differences:
`ctx.notices(render, posted=)` returns the `NoticeSet`, whose `update(keys)` posts, edits and redacts; `resolve_room()`
is on `ctx.bot` and isn't privileged; `User.link()` is a coroutine (it needs the display name); `mention()` isn't there,
`link()` mentions.

**Done (phase 5):** the backend boundary below, see [Phases](#phases). **Done (phase 6):** the Rust module behind it,
`core/rust_backend.py`.

**Two boundaries:**

- `smith_api.host.Host`: what plugins see, one instance per plugin, carrying the plugin's name, configuration and data.
- `core.backend.Backend` (phase 5, done): what the core sees of the Matrix client, one instance for the bot, implemented with
  matrix-nio and later with the Rust module. Every `Host` is built on it, as are the plugin loader, callbacks, room
  upgrades and membership. Besides sending, editing, redacting and reacting, the loader itself needs: fetching an event
  (checking that an edit is by the edited message's sender, and its age), redacting the click on a button with the
  homeserver's `M_FORBIDDEN` reported as such, and a user's power level in a room.

**Events are converted once, at the boundary:** the callbacks (on matrix-nio) or the Rust module hand `smith_api.types`
events to the loader, which dispatches them to commands, handlers, watches and buttons without knowing the backend. Only
the adapter of the old interface turns them into nio-like events (see [Compatibility](#compatibility)).

**Finding plugins:** a plugin's code, configuration and data may be in three different places (see
[Where plugins keep their files](#where-plugins-keep-their-files)): its code in one of the plugin folders, read-only e.g.
in a container image or a volume, its configuration in the configuration folder, its data in the data folder. The loader
joins them by the plugin's name, nothing depends on which plugin folder the code is in. For each plugin folder in order
(`plugins/` first, then the further ones), each subfolder with a `<name>.py` is a plugin named after it.

- The loader imports `<folder>/<name>/<name>.py` as `plugins.<name>.<name>`, whichever folder it's in: it adds every plugin
  folder to the search path of the namespace package `plugins`. Plugins importing their own modules
  (`from plugins.<name> import …`) keep working, and so does a folder of plugins mounted at `/plugins` in a container.
  Today a plugin folder given to `main.py` only works if it's named `plugins` and found on `sys.path`.
- A plugin's name identifies it everywhere: allow and deny lists, its configuration in `<config>/plugins/<name>/` and its
  data in `<data>/plugins/<name>/`. A second plugin of the same name in a later folder is skipped with a warning naming
  both folders, as both would use the same configuration and data. The same goes for two plugins declaring the same
  command: the first one keeps it, the other is named in the warning.
- The loader takes `module.plugin` from the imported module, instead of scanning `sys.modules` for it.
- Errors while loading name the plugin and the folder it's in: a missing requirement (pointing to the plugin's
  `requirements.txt` there), a `DeclarationError` (e.g. a plugin needing a newer `api` than the bot offers) and a
  `ConfigError` with their own messages, anything else with its traceback in the log.
- Plugin folders may be read-only: the bot never writes there. Python's bytecode cache is skipped by Python itself if it
  can't write it, an image can set `PYTHONDONTWRITEBYTECODE` or ship the cache compiled.

**Running handlers:**

- **One lock per plugin,** not per Python module: handlers of a plugin with several modules still run one after another,
  and `Plugin(..., concurrent=True)` turns the lock off for one plugin. The old interface's methods map to their plugin
  through the adapter, so they don't need `functools.wraps` to share its lock.
- **An index of commands and handlers,** built when plugins are loaded and updated when a dynamic registration changes,
  instead of collecting (and deep-copying) every plugin's commands and hooks for each event.
- **Fuzzy matching of commands** considers only commands available in the room, so a close match the user may use isn't
  lost to a better one restricted to other rooms. Power levels are checked afterwards, as today.
- **Errors** are logged with their traceback through the bot's logger, `UserError` is posted as described above.

**Lifecycle:** the loader has explicit steps, which `main.py` calls in this order:

1. `load()`: find and import plugins, read their declarations and configuration.
2. `start()`: load data and state of dynamic registrations from the data folder (migrating data to its `data_version`),
   apply the room map, run `on_start` handlers, start the scheduler.
3. Events are dispatched while the bot syncs.
4. `stop()`: stop the scheduler, stop dispatching, cancel running handlers after a grace period and wait for them, run
   `on_stop` handlers, save the state of dynamic registrations. It runs before `smith_matrix` shuts down, which needs an
   orderly shutdown of its own (see [Spike results](#spike-results)), and on matrix-nio as well.

### Timers

`core/timer.py` checks every 30 seconds whether a timer's day or week (by the server's local time) differs from its last
run. It can't run anything at a given time, as `daily(at=)`, `weekly(on=, at=)` and `ctx.schedule.at()` need, and it
skips runs: `daily` compares only the day of the month (a timer last run on 11 November doesn't run on 11 December),
`weekly` only the week number (a year later, it doesn't run in the same week).

It's replaced by a scheduler:

- Every timer and scheduled call has its next run time, computed from its last one: intervals add to it, daily and weekly
  timers take the next matching time. Times are kept in UTC, `at=` is read in the bot's time zone (new option
  `timezone`, the system's if not set).
- A timer that was due while the bot was down runs once after the start, not once for every missed run.
- The scheduler sleeps until the next run time instead of polling, and wakes up when a registration changes.
- Last and next run times are stored as JSON with the plugin's state in `<data>/plugins/<name>/<name>_state.json`, with
  handlers referred to by name. The old interface's timers are stored the same way.

Done (`core/scheduler.py`), with these differences: the old interface's timers keep being stored in its jsonpickle state
(their last runs as before), until its internals are rebuilt on `smith_api`. The scheduler is woken up after every handler
of a plugin, as the old interface doesn't report changes of its timers, and also wakes up every 30 seconds to expire hooks
and watches. Timers of the old interface without a frequency run every 30 seconds, those raising an exception are tried
again after 30 seconds, as before. `daily()`/`weekly()` of `smith_api` first run at the next matching time, the old
interface's `"daily"`/`"weekly"` right away, as before.

### Bundled plugins

The bundled plugins are rewritten for the new interface one at a time, starting with sample (the reference) and echo,
then the plugins using most of the interface (dates, quote, rss, manage_bot, federation_status), so gaps in the new
interface show early. Their commands, messages, configuration and data stay the same, so `tests/release_tests.py`
checks each conversion unchanged. cashup, coingecko and sonarr are deprecated themselves: they keep running on the
compatibility layer without further changes, until they're removed.

**Done (phase 3):** all other bundled plugins use `smith_api`, translate included. What the rewrites added to it:

- `@plugin.on_old_state`: a plugin rewritten for `smith_api` gets the dynamic hooks, commands and timers of the old
  interface's state once (`core/compat/state.py` reads it without importing the functions it refers to), e.g. the rooms
  songlinks and friendly_frontends were turned on in, or xkcd's announcements still waiting for a reaction. The state is
  set aside as `<name>_state.json.old` afterwards.
- `item(old_names=[...])` for renamed configuration items, read with a warning (songlinks: `API-key` → `api_key`).
- `msgtype=` for `ctx.send()`/`ctx.reply()`, for the chat effects dates celebrates birthdays with.
- `Room.has_name`, `Room.invited` (manage_bot), and FakeBot honours the rooms commands are offered in.
- Data stored as jsonpickle objects is converted by migrations from version 1 (quote, dates, federation_status).

Dynamic timers and hooks set up each day (dates) became static timers and handlers working from the plugin's data. The
deprecation warnings name the plugin and `docs/PLUGINS.md`; the parts of matrix-nio a plugin uses are found in its source
when it's loaded (`core/compat/deprecation.py`), as the compatibility layer itself hands nio's objects around.

## Migration

The bot moves its matrix-nio device to matrix-rust-sdk on its first start on matrix-rust-sdk, without the
admin's help, and only once:

1. matrix-nio syncs the old device one last time, without handling events, to receive the room keys of messages sent
   while the bot was down: senders shared them only with the old device, and logging it out deletes them on the server.
   Skipped with a warning if matrix-nio isn't installed anymore, those messages then can't be decrypted.
2. The bot's matrix-nio store is read by the Python side: the cross-signing private keys
   (`<store>/cross_signing.json`, read without matrix-nio as well) and the room keys, exported in the standard key
   export format by matrix-nio, so only while it's still installed. Reading its SQLite file without matrix-nio isn't
   planned, as it holds pickled Olm sessions (decided 2026-12-20).
3. matrix-rust-sdk logs in with the configured password as a new device: matrix-nio stores its encryption state in a
   format the SDK can't import, so the device can't be kept.
4. It imports the cross-signing keys and signs the new device with them. Users who verified the bot keep trusting it,
   as they verified its master key, not its device.
5. It imports the room keys, so the bot can still read encrypted messages sent before the switch (needed e.g. for
   replies to older messages).
6. It logs out the old device right away and marks the store as migrated. The old store stays untouched, so the bot can
   go back to an earlier version, which logs in as yet another device. Keeping the old device would let it go back
   without losing keys, but senders would keep encrypting for a device nobody reads, and a copy of the old store could
   read new messages (decided 2026-12-11).

If the bot backs up its keys already (see [Key backup on matrix-nio](#key-backup-on-matrix-nio)), steps 2, 4 and 5 can
be done with the recovery key instead: matrix-rust-sdk reads the cross-signing keys and the backup key from secret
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
- Restoring room keys from the backup is left to matrix-rust-sdk: on matrix-nio, the bot only uploads them. It restores
  its cross-signing keys from secret storage, though, if they're missing or don't match the server's.

This gives the migration a second way that doesn't depend on reading matrix-nio's store, protects the bot's keys and
encrypted history against losing the store, and covers the key backup with a recovery key that Matrix 2.0 clients
expect. Once the bot runs on matrix-rust-sdk, it continues the same backup and secret storage by itself.

## Configuration

- `matrix.device_id` is replaced by the device matrix-rust-sdk creates on its first start, kept in its store. On that
  start, it names matrix-nio's store to move from; without it, the bot moves from the only device matrix-nio has a store
  of, and refuses to start if there are several.
- `matrix.device_name` stays, its default changes from `nio-template` to `nio-smith`.
- `matrix.replace_cross_signing_keys` and `matrix.exclude_insecure_devices` keep their meaning.
- New, optional: `storage.store_passphrase`, encrypting the SDK's SQLite store.
- New, optional: `matrix.recovery_key`, the recovery key of secret storage and the key backup, if it isn't in the
  store (see [Key backup on matrix-nio](#key-backup-on-matrix-nio)).
- New, optional: `timezone`, the time zone of daily and weekly timers (`at=`), the system's if not set, see
  [Timers](#timers).
- New, during the transition only: `matrix.backend: nio|rust`, `rust` by default since v0.2.0, see [Phases](#phases).
- New: further plugin folders (`--plugin-dir`, `NIO_SMITH_PLUGIN_DIRS`), see
  [Where plugins keep their files](#where-plugins-keep-their-files).
- New: the configuration and data folders (`--config-dir`/`--data-dir`, `NIO_SMITH_CONFIG_DIR`/`NIO_SMITH_DATA_DIR`),
  both defaulting to the bot's folder, see [Where plugins keep their files](#where-plugins-keep-their-files).

## What switching means for admins

- **Installation:** the bot needs the `smith_matrix` wheel for the installed version, installed with
  `pip install -r requirements.txt` from the release on code.pack.rocks. A prebuilt wheel is provided for Linux x86_64
  only (glibc 2.28 or later, which includes Debian 11 and newer, decided 2026-12-19), since 1.0.0 for aarch64 as well
  (#83). Other platforms (macOS,
  32-bit ARM, musl, Windows) build it from source with `pip install ./rust`, which needs a Rust toolchain from
  [rustup](https://rustup.rs), several GB of RAM and some minutes.
- **Deployments copying the checkout** (rsync, `git pull`) have to install the matching wheel in the bot's virtualenv as
  well, as its version is pinned to the bot's version.
- **Python** stays at 3.13 or later. matrix-nio, python-olm, vodozemac (Python) and pycryptodome are no longer needed by
  the core, plugins may still need aiohttp.
- **First start:** the bot logs in as a new device and logs out the old one. Its device list shows the new device,
  cross-signed by the bot, so clients show no warnings and nobody has to verify the bot again. The first start takes
  longer, as matrix-rust-sdk syncs all rooms once.
- **Store:** matrix-rust-sdk's state and encryption keys live in `<store>/rust/`, an SQLite database. The old store can
  be deleted once the bot runs fine, but keep it as long as going back to an earlier version might be necessary.
- **Going back** to an earlier version needs the old store: the bot logs in as yet another device.
- **Recovery key:** with key backup, the bot logs its recovery key once. Admins should keep a copy outside the store:
  with it, a bot whose store is lost keeps its identity and encrypted history.
- **Logs:** messages of the SDK appear in the bot's log with the module `matrix_sdk...` instead of `nio...`. Plugins
  using deprecated parts of the plugin interface log a warning once per part.
- **Plugins:** keep working, their configuration and data files stay as they are. Plugins still using the old interface
  log a deprecation warning on start. Plugins from other sources that use parts of matrix-nio the compatibility layer
  doesn't offer fail to load, naming the missing parts.
- **Resources:** less CPU for encryption, faster restarts thanks to the persistent room state, a larger store on disk.
- **Service setup:** unchanged, the bot is still started with `python main.py`.
- **Later:** Matrix 2.0 features (OAuth login on homeservers using Matrix Authentication Service, Sliding Sync) become
  possible without further rewrites. OAuth login with a device code (MSC4341, `matrix.login: device_code`) came with
  v0.2.0.

## Phases

Tracked in the milestone [Rust migration](https://code.pack.rocks/alturiak/nio-smith/milestones) on code.pack.rocks:
#62 lists the phases, #52 to #60 hold their steps (one issue per phase, in this order), #61 the questions decided while planning, see [Decisions](#decisions).

1. **Spike (go/no-go), done:** a minimal Rust module, checking against the local Synapse of the test environment (see
   [Spike results](#spike-results)):
   - password login, session restore and classic sync
   - pyo3-async-runtimes under uvloop
   - sending raw content with custom fields, receiving custom and unknown events with their full JSON
   - importing existing cross-signing private keys into the SDK, and room keys exported from matrix-nio's store
   - recovering from secret storage and a key backup written by another client, e.g. Element, with a recovery key
   - in-room emoji verification started by matrix-js-sdk, in a direct chat only
   - identity-based key sharing matching `exclude_insecure_devices` (MSC4153)
   - power levels of room version 12, room previews
   - abi3 manylinux wheels (built in a container, see phase 7)
2. **Plugin interface:** `smith_api`, implemented on matrix-nio first, the old interface rebuilt on it in
   `core/compat/`, `docs/PLUGINS.md`. This doesn't depend on Rust and is developed on `master`, so plugins can move to
   the new interface before the switch. Started with `smith_api` and `core/smith_host.py` (commands, events, timers,
   typed configuration, echo ported), then:
   - the plugin loader running smith_api declarations itself, the old interface as its adapter (see
     [Plugin loader](#plugin-loader)), before the parts of `smith_api` that store something: done
   - the parts that store something: `ctx.data` with migrations, watches, buttons, dynamic commands: done
   - finding plugins in several folders (`--plugin-dir`, `NIO_SMITH_PLUGIN_DIRS`), one lock per plugin, the index of commands, the lifecycle steps: done
   - the scheduler (see [Timers](#timers)) and `ctx.schedule`: done
   - the configuration and data folders (see [Where plugins keep their files](#where-plugins-keep-their-files)), `ctx.files`, `plugin.resource()`: done
   - `docs/PLUGINS.md`: done; the old interface moved to `core/compat/plugin.py`: done
   - `Member`/`ctx.users`, `NoticeSet`, the rest of `ctx.bot`, `ctx.federation`, images, privileged services,
     `smith_api.testing`, `User`/`Room` arguments, usage lines in help: done
   - checks in `tests/release_tests.py` through the sample plugin, rewritten for `smith_api` as the reference: done
   - decided (2026-12-12): rebuilding the old interface's internals on `smith_api` moves to phase 5, with the
     compatibility module for the `client` old plugins get; the deprecation warnings follow phase 3
3. **Bundled plugins, done:** rewritten for `smith_api` one at a time, see [Bundled plugins](#bundled-plugins), except
   the deprecated cashup, coingecko and sonarr; the old interface is deprecated, with a `docs/BREAKING.md` entry.
4. **Key backup on matrix-nio, done:** recovery key, secret storage and key backup as described above, on `master` in
   `core/keybackup.py` (4c66126), on by default (`matrix.key_backup`, decided 2026-12-13). Secret storage or a backup
   the bot can't read is replaced under the same conditions as cross-signing keys: the bot is the account's only session,
   or `replace_cross_signing_keys` is set (decided 2026-12-13). Checked against the spike module: matrix-sdk recovers the
   cross-signing keys and the backup key with the recovery key, its recovery and backup state are `Enabled`, and it
   decrypts all 289 encrypted events of the test environment's recent rooms from the backup. Going beyond the plan,
   the bot restores its cross-signing keys from secret storage with the recovery key if they're missing or don't match
   the server's (ee8d87e, asked for 2026-12-13); room keys are still only backed up.
5. **Backend boundary:** everything in the core that talks to matrix-nio goes behind one interface (`core.backend.Backend`),
   implemented with matrix-nio: the callbacks convert events to `smith_api.types` there, every plugin's `Host` is built
   on it, and so are the plugin loader's own calls (see [Plugin loader](#plugin-loader)). The old interface's internals
   (`core/compat/plugin.py`) are rebuilt on `smith_api` here, with the compatibility module for its `client`. Developed
   on `master`, as it doesn't depend on Rust. **Done** (9478e61, b38e848):
   - `core/backend.py`: `Backend` (rooms as `RoomInfo` as of the last sync, power levels, sending, redacting, typing,
     uploading, events, edits as an async iterator, state, members, profiles, aliases, room summaries, joining, leaving,
     forgetting, `run()`) and `EventSink` (`on_message`, `on_notice`, `on_reaction`, `on_invite`, `on_sync`), implemented
     by `core/callbacks.py`. Failed requests raise `MatrixRequestError` with `status` and `errcode`.
   - `core/nio_backend.py`: matrix-nio behind it, with everything `main.py` did (client, room cache, cross-signing,
     verification, device trust, key backup, login loop); `core/niosend.py` holds its sending. Events are converted once
     (`core/events.py`), messages from untrusted devices are dropped there. Message content is built backend-independently
     (`core/messages.py`).
   - `matrix.backend: nio|rust`, `rust` exits as not available yet.
   - Decided (2026-12-19): the old interface keeps its adapter (`LegacyPlugin`) instead of registering as smith_api
     declarations; its internals send through the backend, and plugins get `CompatClient`, `CompatRoom` and events parsed
     from the `smith_api` events (`core/compat/client.py`). They're built from matrix-nio's classes if it's installed,
     otherwise from the stand-in registered as `nio` (`core/compat/nio_standin.py`), so `isinstance()` checks keep working.
     Going beyond the plan, on matrix-nio what the compatibility layer doesn't offer falls back to nio's own client and
     rooms, with a warning once per plugin and name, so old plugins don't lose anything before the switch.
   - Outside `core/nio_backend.py` and the modules behind it, the core imports without matrix-nio installed.
6. **Rust module, done:** the components listed above and the migration, on matrix-sdk 0.21.0. The compatibility layer
   needed no changes, as it's built on the backend (phase 5).
   - `rust/src/`: the module `smith_matrix` (`client.rs`, `verification.rs`, `logging.rs`, `convert.rs`), replacing the
     spike; `core/rust_backend.py` builds the backend on it, `core/rust_migration.py` moves the bot from matrix-nio.
   - Events are decrypted from every device, the backend decides by the sender's trust: devices cross-signed by their
     owners are trusted, also if the bot hasn't verified the owner; keys from matrix-nio's export or the backup
     (`InsecureSource`) only for events sent before the switch.
   - The first sync after the migration continues from matrix-nio's last sync token, with the rooms' complete state:
     messages sent while the bot was down are handled once, older ones aren't handled again. A first sync without a
     token (a new device without matrix-nio) only hands over invites, not the rooms' latest events.
   - Checked against the release tests' environment (moved from matrix-nio, then restored): migration with 466 of 466
     room keys, a command sent while the bot was down answered once, cross-signing, secret storage and key backup,
     invites and direct chats, commands in encrypted, unencrypted and federated rooms, MSC4153, verification refusals,
     the rate limit, buttons, edits, images, profiles. Emoji verification of the bot by a user, which the release tests
     don't cover, works with a client (checked on the live bot, 2026-12-19).
   - New options: `storage.store_passphrase`; `matrix.device_id` is only needed for matrix-nio, `matrix.device_name`
     defaults to `nio-smith` with `rust`.
   - Found on the live bot (2026-12-19): with `matrix.device_id` removed from the configuration, as the sample suggested
     for `rust`, the migration didn't find matrix-nio's store and the bot logged in as a new device without taking
     anything over. It now moves from the only device matrix-nio has a store of, and refuses to start if there are
     several without `matrix.device_id`; `testenv.py start --migrate` removes `matrix.device_id` to cover it.
   - Also found on the live bot: Sable (like Element X) sends reactions unencrypted to encrypted rooms, which the bot
     ignored on both backends under MSC4153; accepted with `matrix.accept_unencrypted_reactions` (on by default) since.
     Otherwise the live bot works on matrix-rust-sdk: the migration (2008 of 2008 room keys), cross-signing, commands,
     its own reactions in encrypted rooms and emoji verification.
7. **Builds, done:** `tools/release.py` builds the wheel on parzival, not on the Forgejo runner, and attaches it to the
   release on code.pack.rocks instead of a package registry (decided 2026-12-19):
   - `version` sets the version of the bot and the module together (`pyproject.toml`, `rust/Cargo.toml`,
     `rust/Cargo.lock`), the URL of the wheel in `requirements.txt` and `pyproject.toml` and the tag in `docs/SETUP.md`;
     the bot warns on start if the module's version differs from its own.
   - `wheel` builds `smith_matrix-<version>-cp313-abi3-manylinux_2_28_x86_64.whl` with maturin in its container under
     Podman and checks that it imports with the bot's version; `upload` attaches it to the release (or its draft).
   - `requirements.txt` and `pyproject.toml` install the wheel on Linux x86_64 from the release's download URL, other
     platforms build it with `pip install ./rust` (`docs/SETUP.md`). Until the first release with the wheel, they have no
     such line.
   - `.forgejo/workflows/github-release.yml` copies the release's assets to GitHub with it.
8. **Tests, done:** `tests/release_tests.py` runs against both backends, plus a migration from a populated matrix-nio store,
   with and without key backup; `tests/testenv.py` builds the module with `maturin develop`; `docs/TESTING.md` updated.
   - `tests/testenv.py start --backend nio|rust [--migrate] [--key-backup on|off]`; `setup` builds the module, `start`
     rebuilds it when `rust/` changed. Both stores are kept side by side: matrix-nio gets a new device after the
     migration has logged its device out, `--migrate` removes matrix-rust-sdk's store and logs out its device.
   - `tests/release_tests.py --migrate` restarts the bot from matrix-nio on matrix-rust-sdk before the other checks:
     a command sent while the bot was down is answered once, commands handled before aren't handled again, and a
     message from before the switch is read (`sample_read_reply`), with the key backup and without it.
   - Found by the runs on matrix-rust-sdk: matrix-sdk never encrypts reactions, patched in `rust/vendor/` (decided
     2026-12-19, to be checked with every new release of matrix-sdk); `member_count` counted only joined members, not
     invited ones as `smith_api` documents. On matrix-nio: retrying rate-limited joins and leaves failed since phase 6
     (`asyncio` no longer imported in `core/membership.py`). In the manage_bot plugin, `bot_rooms_list` failed with
     more than about 300 rooms, as the message got larger than homeservers accept.
   - Going back to matrix-nio after the switch doesn't work as "Migration" (point 6) expects with `matrix.device_id`
     set: matrix-nio uses the device the migration logged out again, with its old store without uploading its keys, or
     with a new store under the same id with new keys, which clients refuse. It needs a new `matrix.device_id` and the
     old device's store removed, as `tests/testenv.py` does: described for admins in `docs/SETUP.md` ("Switching to
     matrix-rust-sdk") since v0.1.1.

   Phases 6 to 8 are developed on `rust-rewrite` and merged into `master` together, once the wheel builds and the
   release tests pass against both backends, before the first release of phase 9, which is the first with the wheel.
9. **Releases:** one release with matrix-rust-sdk optional (`matrix.backend: nio`, default), the next with it as the
   default, then matrix-nio is removed, each announced in `docs/BREAKING.md`. The versions follow semantic versioning
   (decided 2026-12-13, see "Versions" in `README.md`): the one removing matrix-nio is 1.0.0, the one before it changes
   a default (`matrix.backend: rust`) and is a minor release of 0.x. The first one, v0.1.1 (2026-12-19), is done: a
   patch release, as adding matrix-rust-sdk as an option broke nothing, with the wheel attached and the release tests
   passed on both backends. The live bot has run on matrix-rust-sdk since 2026-12-19. The second one, v0.2.0
   (2026-12-21), is done: it makes matrix-rust-sdk the default, with the warning below and the upgrade path in
   `docs/SETUP.md` for bots kept on matrix-nio, and adds the device code login (see `docs/MSC4341_PLAN.md`). The live
   bot runs v0.2.0. The old plugin interface keeps working through the compatibility layer until 1.0.0, which removes it
   together with matrix-nio (decided 2026-12-21).
   v0.3.0 (2026-12-23) is the last release with matrix-nio and the old plugin interface: it moves every bot to
   matrix-rust-sdk (see "Forced switch" below).
   The upgrade paths in `docs/SETUP.md` then name the last release with matrix-nio as the one to run at least once on
   matrix-rust-sdk before 1.0.0: without matrix-nio, the migration can't take over the room keys of its store (messages
   from before the switch only from the key backup, those sent while the bot was down not at all).
   As changing the default doesn't move bots with `matrix.backend: nio` set explicitly, and the upgrade paths are only
   read by some admins, these safeguards make sure no bot reaches 1.0.0 unmigrated without noticing (decided 2026-12-20):
   - **Warning:** from the release changing the default on, every start on matrix-nio logs a warning, at WARNING and
     not just once, that matrix-nio is removed in 1.0.0, that 1.0.0 can't take over the room keys of its store, and
     that the bot should be switched to matrix-rust-sdk before, naming "Switching to matrix-rust-sdk" in
     `docs/SETUP.md`.
   - **Forced switch** (decided 2026-12-22, replaces the warning): v0.3.0 always runs on matrix-rust-sdk and ignores
     `matrix.backend: nio`, so every bot that has run it once can run 1.0.0. matrix-nio's backend stays in v0.3 for the
     release tests only, which need a bot on matrix-nio to move (`NIO_SMITH_TEST_BACKEND=nio`).
   - **Start-up check**, for bots skipping v0.3: 1.0.0 refuses to start if it finds a matrix-nio store that isn't marked as migrated, naming
     the last release with matrix-nio to run once on matrix-rust-sdk first. An explicit config option lets an admin
     start anyway, accepting the loss of the room keys (keeping those in the key backup); a bot without a matrix-nio
     store, or one already migrated, starts as usual.

## Removing matrix-nio and the old plugin interface (1.0.0)

What 1.0.0 removes or changes, from an inventory of `master` on 2026-12-20 (line counts rounded). Done on the branch
`1.0` (2026-12-22), one commit per issue, merged into `master` after v0.3.0 has been released and `release-0.3.x`
branched off it (see [Versions](../README.md#versions)). Found while doing it:
- The release tests' clients stay on matrix-nio, and they check the bot's keys with the bot's former implementation: the
  test users' cross-signing and reading the bot's secret storage and key backup moved to `tests/crosssigning.py` and
  `tests/keybackup.py`, `tests/requirements.txt` lists matrix-nio, pycryptodome and vodozemac for them.
- jsonpickle doesn't decode objects whose class can't be imported, nor anything inside them: `core/oldstate.py` reads
  the objects of `core.plugin` and `core.timer` in the old interface's state as `OldObject`.
- matrix-nio is still installed where the release tests run: the plugin loader keeps plugins from importing it with a
  finder on `sys.meta_path` (`MatrixNioBlocker`), so a plugin importing it is skipped there too.
- federation_status, friendly_frontends, rss and uptimerobot used aiohttp without listing it, as matrix-nio installed
  it: their `requirements.txt` list it now.
- `smith_matrix` still offers `import_room_keys()`, which nothing calls anymore: left for a later release of the
  module, as removing it changes the wheel.
- `docs/TESTING.md` still gives many log lines as matrix-nio logged them, with the table of how the bot logs them on
  matrix-rust-sdk ("Log lines of matrix-nio"): rewriting them is left for later.

Tracked in the milestone "1.0.0" on code.pack.rocks: #70 lists the steps, #64 to #69 and #71 hold them. The old plugin
interface goes too (decided 2026-12-21): once the deprecated
plugins are removed, no bundled plugin uses it, so its compatibility layer would stay untested, kept only for plugins
from other sources, and removing it later would take a major release of its own.

**Core modules only matrix-nio uses** (about 3,300 lines): `core/nio_backend.py` (420), `core/verification.py` (370,
emoji verification on matrix-nio; `core/verification_messages.py` stays, matrix-rust-sdk uses it), `core/crosssigning.py`
(360), `core/keybackup.py` (570), `core/devicetrust.py` (230), `core/roomcache.py` (150), `core/niosend.py` (150),
`core/membership.py` (110), `core/roomsummary.py` (50), `core/devicestore.py` (30), `core/niofixes.py` (30).

**Core modules that stay, without their matrix-nio parts:**
- `core/powerlevels.py` (100): only `CREATOR_POWER_LEVEL` and `has_privileged_creators()` are used by
  `core/rust_backend.py` and `core/roomupgrade.py`, the workaround for room version 12 on matrix-nio goes.
- `core/rust_migration.py` (220): exporting the room keys from matrix-nio's store (`export_from_nio()`, which needs
  `core/devicestore.py` and matrix-nio) goes. It's replaced by the start-up check of [Phases](#phases) (9): a matrix-nio
  store not marked as migrated stops the start, unless the admin accepts the loss of its room keys with a new option.
  Taking over the cross-signing keys from `cross_signing.json` stays, as it doesn't need matrix-nio.
- `core/config.py`: `matrix.backend` is removed (a configured `rust` is accepted with a warning, as is `nio`, which bots
  moved by v0.3 may still have set), `matrix.device_id` is only read to find matrix-nio's store for the check, the
  default of `matrix.device_name` is `nio-smith`. `main.py`: `create_backend()` and the warning on matrix-nio go.
- `core/chat_functions.py`, `core/compat/client.py`: they build matrix-nio's responses, rooms and events through
  `nio()`, which would always be the stand-in (`core/compat/nio_standin.py`) then. They go with the old plugin
  interface, see below.

**The old plugin interface** (about 2,900 lines), deprecated since v0.1.0 (#71):
- Deleted: `core/compat/plugin.py` (1,700), `core/compat/client.py` (320), `core/compat/nio_standin.py` (320),
  `core/compat/legacy.py` (230), `core/compat/deprecation.py` (90), `core/chat_functions.py` (150), `core/timer.py`
  (40), `core/bot_commands.py` (30), `core/plugin.py`.
- `core/pluginloader.py`: no `LegacyPlugin`, no stand-in installed for `nio`. A plugin importing `core.plugin` or
  matrix-nio is skipped with an error naming "Moving from the old interface" in `docs/PLUGINS.md`. `get_plugins()` and
  `PluginView` (`core/smith_runtime.py`) stay only as far as smith_api plugins need them.
- Stays: converting what the old interface stored, for plugins coming from it: `core/compat/state.py` (moved out of
  `core/compat/`), `smith_api.oldstate` and `@plugin.on_old_state`, and the jsonpickle data read as version 1 by
  `core/smith_data.py`, so `jsonpickle` stays a requirement. State files hold objects of `core.plugin`
  (`core.plugin.PluginHook`): they have to be read without that module.
- Docs: the old interface's description in `plugins/README.md` goes, "Moving from the old interface" in
  `docs/PLUGINS.md` stays for plugins from other sources.

**Plugins:**
- `federation_status` imports `Crypto.Signature.eddsa` (pycryptodome), which only the core's `requirements.txt` installs:
  move it to `cryptography`'s Ed25519, which its `requirements.txt` already lists, before pycryptodome goes. Done on
  `master` (#64), released with v0.3.0.
- `sonarr` imports from matrix-nio directly, `cashup` and `coingecko` use the old plugin interface: all three are
  deprecated, and are removed rather than ported (see `docs/BREAKING.md`, v0.1.0).

**Requirements:** `matrix-nio[e2e]`, `pycryptodome` and `vodozemac` leave `requirements.txt` and `pyproject.toml`.
`aiohttp` stays where plugins need it. `smith_matrix` becomes the only Matrix client.

**Tests and docs:** `tests/testenv.py` and `tests/release_tests.py` lose `--backend` and `--migrate`, and gain a check
of the start-up check and one of a plugin of the old interface being skipped. `docs/TESTING.md` ("Backends"),
`docs/SETUP.md` ("Switching to matrix-rust-sdk", "Upgrade paths": the last release with matrix-nio), `README.md`
(requirements, the matrix-nio badge), `docs/MSCs.md` (the matrix-nio column) and `sample.config.yaml` follow.

**Order:** the plugin fix first, in v0.3.0 (a minor release, as it announces the removal of the old plugin
interface in `docs/BREAKING.md`), then 1.0.0 with everything else.

## Spike results

Go: everything the plan relies on works with matrix-sdk 0.20.0 (the module uses 0.21.0 since phase 6, see
[Decisions](#decisions)). The spike was `rust/` (the module `smith_matrix`, values
crossing the boundary as JSON) and `rust/spike.py` (replaced by the module of phase 6, see git history), which ran its checks against a separate test environment
(`~/nio-smith-spike`, ports 8181/8182 and 8581/8582) with the bot running on matrix-nio at first, then moves the bot to
matrix-rust-sdk. All 27 checks pass, on Python 3.14 with uvloop, against Synapse 1.166.0.

| Item | Result |
|---|---|
| Password login, session restore, classic sync | works |
| pyo3-async-runtimes under uvloop | works: Rust calls are awaited like coroutines, events reach Python through an async queue |
| Raw content with custom fields, custom event types with their full JSON | works, also in encrypted rooms |
| Importing the bot's cross-signing private keys | works: `cross_signing.json` holds the seeds in the format the SDK imports (`import_secrets_bundle`). Users who verified the bot on matrix-nio keep trusting it, and see the new device as verified |
| Room keys exported from matrix-nio's store | works: matrix-nio's `export_keys()` reads its vodozemac-based store, the SDK imports the file, and messages received before the switch are decrypted |
| Secret storage and key backup with a recovery key | works: another device recovers the cross-signing keys and the backup key, downloads the room keys from the backup and decrypts messages from before the switch. The backup was written by the SDK itself, not by Element |
| Emoji verification in direct chats, refused in other rooms | works, with rust-sdk on both sides, also against the bot on matrix-nio |
| Identity-based key sharing (MSC4153) | works: devices that aren't cross-signed get no room keys |
| Power levels of room version 12 | works: the creator has infinite power |
| Room previews of invites | works |
| abi3 manylinux wheel | a wheel for every Python ≥ 3.13 (`cp313-abi3`), 26 MB; the release build takes 2.5 minutes on 24 threads. Built in the maturin container (`ghcr.io/pyo3/maturin`) as `manylinux_2_28_x86_64`, which runs on glibc 2.28 and later. Built by `tools/release.py` since phase 7 |

Findings the implementation has to handle:

- **Keys from an export or a backup can't be decrypted with the strict trust requirement.** The SDK marks them as coming
  from an insecure source, and its `CrossSigned` trust requirement (the equivalent of `exclude_insecure_devices`) refuses
  them. The bot decrypts events from every device instead, and decides by the sender's verification state, which comes
  with each decrypted event: events from devices that aren't cross-signed (`UnsignedDevice`) are dropped, events from
  imported keys (`InsecureSource`) are only accepted if they were sent before the switch.
- **Verification requests sent together with a new direct chat are ignored** if the SDK doesn't know the sender's devices
  yet, which is the case when a user creates the direct chat and requests verification right away. Querying the inviter's
  keys before joining fixes it.
- **Member counts:** the room summary's counts are 0 unless members are lazy-loaded, as Synapse only sends them then.
  Counts are taken from the member list, or the sync uses lazy-loading.
- **Logging at shutdown:** pyo3-log calls into Python from the SDK's threads, which crashes the interpreter if a
  background task logs while Python shuts down (the spike script ends this way). The module needs an orderly shutdown (stopping the sync and the SDK's
  tasks first), or a log bridge that queues records for the asyncio loop.
- **Timing:** verification and trust updates arrive asynchronously, checks and code have to wait for the state instead of
  reading it once.

## Decisions

Questions answered while planning (2026-12-11, #61):

- No prebuilt wheels for 32-bit ARM or Windows, they build the module from source.
- The old device is logged out right away, after a last sync, see [Migration](#migration).
- The project keeps its name `nio-smith` for now, although it refers to matrix-nio. `construct` and `operator` are
  taken in the Matrix ecosystem (a homeserver and its GitHub organization, Kubernetes operators for Synapse) and
  `operator` is a module of Python's standard library; `smith` is free on GitHub but taken on PyPI.
- The plugin interface is named `smith_api` (renamed from `smith`, 2026-12-11): `smith` is taken on PyPI, where a
  dependency of a plugin could bring a module of the same name, and was easily mistaken for the bot itself. `api` alone
  was too generic, next to the web APIs many plugins use.
- The module uses matrix-sdk 0.21.0 instead of the spike's 0.20.0 (2026-12-19): 0.20.0 is affected by the advisories
  published on 2026-12-17 and fixed in 0.20.1, among them GHSA-45gv-27rj-p9hg (an emoji verification can be replaced),
  GHSA-88h7-52fr-r3r8 (unverified keys in an identity), GHSA-f7mj-mq4w-h54w (recovery marking a server-supplied identity
  as verified) and GHSA-5wm5-prvm-whmh (verification invites exposing room history). Raise it with every release of
  matrix-sdk fixing advisories.
- Phase 5 is developed on `master`, phases 6 to 8 on `rust-rewrite`, merged into `master` together (2026-12-14). The
  backend boundary doesn't depend on Rust, and on `master` later core changes don't have to be merged across it. The
  Rust module only reaches `master` with the builds publishing its wheels and the tests running against both backends,
  so installing the bot never needs a Rust toolchain.
- Phase 7 (2026-12-19): only Linux x86_64 gets a prebuilt wheel for now (aarch64 since 1.0.0), built
  locally on parzival rather than on the
  Forgejo runner on otter, and attached to the release rather than published to the package registry, so a release
  holds everything it needs.
