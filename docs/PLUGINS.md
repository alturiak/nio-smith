Writing plugins with smith_api
===

`smith_api` is the plugin interface of nio-smith: plugins declare their commands, event handlers and timers with
decorators, and their handlers get a typed context offering what they may use. Nothing of the bot's core or its Matrix
client is reachable from it, so plugins keep working whichever Matrix client the bot runs on.

The [sample plugin](../plugins/sample/sample.py) shows most of the interface, and serves as a template.

The old interface (`core.plugin.Plugin`) was removed in 1.0.0, together with matrix-nio (see [BREAKING.md](BREAKING.md)):
a plugin importing `core.plugin` or matrix-nio is skipped with an error. See
[Moving from the old interface](#moving-from-the-old-interface).

## A first plugin

A plugin is a folder in one of the plugin folders (see [Installing other plugins](../plugins/README.md#installing-other-plugins)) with a module of the same name, defining the
object `plugin`: `plugins/echo/echo.py`.

```python
from smith_api import CommandContext, Plugin, escape

plugin = Plugin("echo", category="General", description="A very simple Echo plugin")


@plugin.command()
async def echo(ctx: CommandContext, *words: str):
    """make someone agree with you for once"""
    await ctx.reply(escape(" ".join(words)))
```

`!echo Great Scott` makes the bot answer `Great Scott`. The first paragraph of the docstring is the command's help text,
`escape()` shows the text as it is, see [Text from users and websites](#text-from-users-and-websites).
All handlers are coroutine functions (`async def`).

`Plugin(name, category=, description=, config=, data_version=, concurrent=, privileged=, api=)`:

- `name`: the plugin's name, also the name of its folder and files
- `category`, `description`: where help lists it, and one line about what it does
- `config`: a dataclass describing its configuration, see [Configuration](#configuration)
- `data_version`: the version of the format of its data, see [Data](#data)
- `concurrent`: let its handlers run at the same time. By default, the handlers of a plugin run one after another, so a
  handler doesn't have to protect the plugin's data against another one changing it meanwhile
- `privileged`: let it change the bot's rooms, for administering the bot: `await ctx.leave_room(room_id, forget=)`
  (forgetting the room drops the bot's copy of its history) and `await ctx.request_room_upgrade(old_room_id,
  new_room_id)` (moving everything to another room as after a room upgrade, without verifying that it is the
  replacement). Other plugins get a `PrivilegeError`.
- `api`: the version of `smith_api` the plugin is written for (`smith_api.API_VERSION`), a newer one than the bot offers
  keeps it from being loaded. Version 2 added `@plugin.on_old_state`, `item(old_names=)`, `Room.has_name`, `Room.invited`,
  `Room.read_message()`, `Message.reply_to` and `msgtype=` for `send()` and `reply()`, version 3 `ctx.bot.find_room()`
  and `ctx.bot.build`, version 4 `ctx.bot.backend`,
  `ref=` for `send()`, `reply()` and `SentMessage.edit()`, `Message.ref` and `Room.ref_of()`, `escape()`, `code()` and
  `user_link()`

## Declarations

| Declaration | For |
|---|---|
| `@plugin.command(name=, power_level=, rooms=)` | a command, see [Commands](#commands) |
| `@plugin.on(Message \| Reaction \| Edit, rooms=)` | events, see [Events](#events) |
| `@plugin.every(interval)`, `@plugin.daily(at=)`, `@plugin.weekly(on=, at=)` | timers, see [Timers](#timers) |
| `@plugin.handler` | a handler dynamic registrations refer to, see [Dynamic registrations](#dynamic-registrations) |
| `@plugin.on_start`, `@plugin.on_stop` | when the bot starts and stops, e.g. to open and close a session with a service |
| `@plugin.on_room_upgrade` | moving what the plugin keeps about a room to its replacement |
| `@plugin.on_old_state` | taking over the dynamic registrations of the old interface, see [Moving from the old interface](#moving-from-the-old-interface) |
| `@plugin.migration(from_version=)` | converting stored data to the next `data_version` |

Options of declarations may be read from the plugin's configuration, as a function of it:
`@plugin.command(power_level=lambda config: config.power_level)`.

## Commands

The arguments of a command are the handler's parameters after the context, parsed from what the user sent:

```python
@plugin.command("rss_add", power_level=50)
async def rss_add(ctx: CommandContext, url: str, label: str = ""):
    """subscribe this room to a feed"""
```

- Parameters are `str` (also if not annotated), `int`, `float` or `bool` (`yes`/`no`, `on`/`off`, ...), optional if
  they have a default (`where: Room | None = None`), and at most one `*name` at the end takes all remaining arguments.
- `User` parameters take a user id, a link to a user, or the display name of a member of the room (one word, ignoring
  case), `Room` parameters a room id, a room address (`#name:server`) or a link to a room. They get a `User` or `Room`,
  an unknown one is answered like a wrong argument.
- Wrong arguments are answered with what's wrong and the usage line generated from the signature
  (`Usage: !rss_add <url> [<label>]`), the handler isn't run. Help lists commands with their usage lines.
- `ctx.args` has the arguments as given, `ctx.command` the command's name, `ctx.event` the message containing it.
- `power_level` is what users need in the room, `rooms` the rooms the command is offered in (all if not given).
- Mistyped commands are matched against the commands offered in the room, if rapidfuzz is installed.

## Events

```python
@plugin.on(Message, rooms=lambda config: config.room_list)
async def links(ctx: EventContext[Message]):
    if "youtube.com" in ctx.event.body:
        await ctx.reply("Here's a friendlier frontend: …")
```

- `Message`: messages that don't contain commands, with `body`, `formatted_body` and `reply_to` (the event id of the
  message it replies to, e.g. to read it with `ctx.room.read_message()`). A command's message is `ctx.event`
- `Reaction`: reactions, with `key` and `relates_to` (the event reacted to)
- `Edit`: edits of messages by their sender that don't contain commands, of the room's latest message, with `replaces`,
  `new_content`, `body` and `formatted_body`. Watch the edits of a specific message instead, see
  [Dynamic registrations](#dynamic-registrations)

Every event has `id`, `room_id`, `sender`, `timestamp`, and `source` and `content` for everything else.

## Contexts

Each handler gets one context: `CommandContext`, `EventContext[E]`, `ButtonContext`, `TimerContext`, `UpgradeContext`,
or `Context` for start and stop handlers. They share:

| Member | What it offers |
|---|---|
| `ctx.config` | the plugin's configuration, an instance of its `Config` |
| `ctx.data` | the plugin's data, see [Data](#data) |
| `ctx.files` | the plugin's folder in the data folder (a `pathlib.Path`), for caches, downloads and other files it writes |
| `ctx.bot` | `user_id`, `server_name`, `command_prefix`, `version`, `build` (the commits since the release of the version, e.g. `+5 (cf8b1f2)`, "" for a release), `backend` (the Matrix client: `rust`, `nio` before 1.0.0), `timezone`, `rooms()`, `is_in_room(room_id)`, `rate_limited` (the homeserver has rate-limited the bot's messages within the last minute, e.g. to leave out optional edits), `plugins()` (the loaded plugins with their commands and usage lines, e.g. for help), `resolve_room(room_id)` (the room replacing a room after room upgrades), `await find_room(address)` (a room given by its id, address or matrix.to link, as users give rooms in commands, None if it isn't one) |
| `ctx.users` | `await find(room_id, name, strictness=, fuzziness=)`: a member of a room by display name (`strict`, `loose` ignoring case, or `fuzzy`), `await profile(user_id)`: a user's global profile |
| `ctx.federation` | `servers(room_ids)`: the servers of the members of rooms (all rooms of the bot if none are given), `users_on(servers, room_ids)`: their members on given servers (go through all members once, so ask for all servers at once, not for each), `rooms_on(server)`: the rooms the bot shares with users of a server, as of the last sync |
| `ctx.log` | the plugin's logger |
| `await ctx.send(room_id, text, notice=True, markdown=True, expanded=, link_previews=, mention_room=, mentions=, delay=, msgtype=, ref=)` | sends a message or notice (the default) to a room, returning a `SentMessage` |
| `await ctx.send_image(room_id, image, caption=, markdown=, link_previews=)` | sends an image (a `PIL.Image.Image`), uploaded encrypted in encrypted rooms, returning a `SentMessage`; a fetched JPEG keeps its format, others are sent as PNG |
| `await ctx.fetch_image(url)` | a JPEG, PNG, GIF or WebP image from a public address, `None` if it couldn't be fetched or isn't one |
| `ctx.notices(render, room_id=, posted=, link_previews=)` | a `NoticeSet`, notices kept in step with a set of keys, see [Dynamic registrations](#dynamic-registrations) |
| `ctx.watch(...)`, `ctx.unwatch(...)`, `ctx.watching(...)` | waiting for events, see [Dynamic registrations](#dynamic-registrations) |
| `ctx.schedule` | scheduled calls, see [Timers](#timers) |
| `ctx.commands` | dynamic commands, see [Dynamic registrations](#dynamic-registrations) |

Contexts of commands, events and buttons also have:

| Member | What it offers |
|---|---|
| `ctx.room` | `Room` with `id`, `name`, `version`, `encrypted`, `member_count`, `is_direct`, `has_name` (a name or an address, clients name other rooms after their members), `invited` (the invited members), `await members()`, `await member(user_id)`, `await power_level(user_id)`, `await read_message(event_id)` (a `Message` in the room, e.g. the one a command replies to: its current text with edits, notices too, `None` if the bot can't read it or doesn't trust the device it was sent from), `await ref_of(event_id)` (what the plugin attached to a message of the bot, see [Messages showing items](#messages-showing-items)), `message(event_id)` (a `SentMessage` to edit, redact or react to) |
| `ctx.sender` | `User` with `id`, `server`, `await display_name()`, `await link()` (a link with the display name, which mentions the user) |
| `await ctx.reply(text, ...)` | sends to the room of the command or event, like `send()` |

`SentMessage`: `id`, `room_id`, `await edit(text, ref=)`, `await redact(reason)`, `await react(key)`,
`await add_buttons({key: handler})`, `await remove_buttons(keys)`, `buttons()`.

`expanded` is Markdown shown only after expanding the message, e.g. details below a summary. `mentions` decides whether
users linked with `link()` or `user_link()` are notified, `mention_room` whether the whole room is (`@room`). `delay` shows the bot as typing
for up to a second before sending a message. `msgtype` sends a message with another msgtype than `m.text`, e.g. a chat
effect like `nic.custom.confetti`, which Element shows to everyone who has the room open if the text is its emoji.

### Text from users and websites

Messages are converted from Markdown, and may contain HTML. Escape everything that isn't written by the plugin itself, also
in a `UserError`: arguments of commands, display names, titles of pages, errors of other servers. Otherwise, users can have
the bot post links, images and formatting of their choice.

    from smith_api import code, escape, user_link

    await ctx.reply(f"**{escape(title)}** added by {await ctx.sender.link()}")
    raise UserError(f"There's no room {code(name)}.")

- `escape(text)` shows a text as it is, in Markdown as well as with `markdown=False`.
- `code(text)` shows it as code. Don't put text in backticks yourself, it could contain some.
- `user_link(user_id, text)` links a user with another text than their display name, `User.link()` and `Member.link()` with
  their display name. Only these links mention users: a link to matrix.to written any other way is only a link.

`await ctx.fetch_image(url)` only fetches from public addresses, up to 20 MiB and 50 million pixels (WebP: 31 million, GIF,
animated PNG and CMYK JPEG: 41 million), and within 30 seconds. The images fetched by all plugins together may take 520 MB of
memory: more of them wait until others are sent or no longer used, for up to a minute, then it's `None`. So don't keep images
longer than needed. If a plugin fetches addresses users decide about itself, it has to make sure of that, see `PublicResolver`
in the plugin rss.

### Messages showing items

A message that shows items of the plugin, e.g. a date or a numbered list of ideas, carries what it shows with `ref=`:
JSON values, which `await ctx.room.ref_of(event_id)` reads back, e.g. for a command replying to the message or a reaction
to it. The plugin doesn't have to remember its messages, also not for how long, and every message it sent can be
replied to, however old.

    sent = await ctx.reply(f"Added {name}", ref={"date": name})
    ...
    reference = await ctx.room.ref_of(ctx.event.reply_to)     # {"date": name}, None if it isn't such a message

- The values are kept in the message's content (`rocks.pack.nio_smith.ref`, by plugin name): encrypted in encrypted
  rooms, but readable by the room's members, so they shouldn't hold more than the message shows.
- Each plugin reads only what it attached itself, and only from messages of the bot: anyone could send a message with
  the same content.
- Edits keep the values, `edit(text, ref=)` replaces them.
- Reading them fetches the message, a request to the homeserver per lookup, and `None` comes back if the bot can't read
  it (see `read_message()`). Messages from before the plugin attached anything have nothing attached.

## Errors

- `raise UserError("That's not a URL, Doc.")` ends the handler and posts the message as a notice to the room of the
  command or event. In a timer, it's logged as a warning.
- Any other exception is logged with its traceback. A failed command is answered with
  ``Sorry, `!rss_add` failed, the bot's log has the details.``
- `sys.exit()` in a plugin counts as such an exception, too, it doesn't end the bot. Parsers for command lines, e.g. argparse
  and click, call it for wrong options and for `--help`, and print the reason to the bot's console: catch `SystemExit`, and
  raise a `UserError` with the usage.
- `MatrixRequestError` (with `status` and `errcode`, e.g. `M_FORBIDDEN`) is raised when the homeserver refuses or fails a
  request, `MatrixConnectionError` when it can't be reached.
- `PrivilegeError` is raised when a plugin that isn't privileged uses a privileged service.

## Configuration

```python
@dataclass
class Config:
    api_key: str  # required: no default
    check_interval: float = 10
    power_level: int = 50
    room_list: list[str] = field(default_factory=list)


plugin = Plugin("rss", category="News", description="Posts new items of RSS feeds", config=Config)
```

The items are read from `plugins/rss/rss.yaml` in the configuration folder. Missing required items and items of the
wrong type keep the plugin from being loaded, with a message naming them; unknown items are logged as a warning. Room
ids in the configuration are translated to their replacements after room upgrades: `ctx.config` is a new instance then, so
take it from the context in each handler instead of keeping it. Ship a `rss.sample.yaml` with the plugin as a template.

An item that has been renamed, e.g. from a name that isn't a Python identifier, is declared with `item()`, which takes
what `dataclasses.field()` takes. Its earlier names are still read if it isn't given by its name, with a warning to
rename it:

```python
from smith_api import item


@dataclass
class Config:
    api_key: str = item(old_names=["API-key"])
```

## Data

`ctx.data` keeps values under keys across restarts, as JSON in `plugins/<name>/<name>.json` in the data folder:

```python
feeds = await ctx.data.get("feeds", {})
feeds[ctx.room.id] = url
await ctx.data.set("feeds", feeds)
```

- `await get(key, default)` returns a copy: changing it changes nothing stored. `await set(key, value)`,
  `await delete(key)`, `await keys()`.
- Values are what JSON can hold: dictionaries with strings as keys, lists, strings, numbers, booleans, None. Tuples are
  read back as lists. Anything else raises a `TypeError`, as do lists and dictionaries nested more than 100 levels deep.
- Changes are written right away. `async with ctx.data.transaction():` writes several changes at once at its end, and
  restores all values if the block raises an exception.
- All of the data is kept in memory, and written with each change. If users can add to it, limit how much and how many, per
  user rather than per room. From 10 MB on, the bot logs a warning with its size, and again each time it has doubled.
- `await ctx.data.backup()` keeps a copy of the data, e.g. before changing much of it. The newest five copies are kept,
  and the first one of each of the last five days with any.

When the format of the data changes, raise `data_version` and declare a migration from the previous version. It gets
all of the data and returns it converted, and runs once, when the plugin is started, with a copy of the file kept next
to it:

```python
plugin = Plugin("rss", category="News", description="…", data_version=2)


@plugin.migration(from_version=1)
def split_by_room(data: dict) -> dict:
    return {"feeds": {room: feeds for room, feeds in data.items()}}
```

Data stored by the old interface is read as version 1. If it contains objects stored by jsonpickle, the migration from
version 1 converts them to JSON values. A plugin whose data can't be read or converted isn't loaded, and data stored by
a newer version of the plugin isn't touched.

## Timers

```python
@plugin.every(lambda config: timedelta(minutes=config.check_interval))
async def check_feeds(ctx: TimerContext):
    ...


@plugin.daily(at="08:00")
async def morning(ctx: TimerContext):
    ...


@plugin.weekly(on="monday", at="00:00")
async def week_start(ctx: TimerContext):
    ...
```

- `every()` runs right away the first time, then at the interval. `daily()` and `weekly()` run at the time of day in the
  bot's time zone (its option `timezone`), the first time at the next matching time.
- Timers remember their last run across restarts. A timer that was due while the bot was down runs once after the start,
  not once for every missed run. A timer isn't started again while it's still running.

`ctx.schedule` runs handlers declared with `@plugin.handler` at a time or at an interval, kept across restarts:

```python
ctx.schedule.at(datetime(2015, 10, 21, 16, 29), arrival, key="hill valley", context={"by": ctx.sender.id})
ctx.schedule.after(timedelta(hours=1), reminder, key=name)
ctx.schedule.every(timedelta(minutes=5), check, first=start)
ctx.schedule.cancel(reminder, key=name)
ctx.schedule.scheduled(reminder)
```

Times without a time zone are in the bot's time zone. Scheduling a handler with the same key again replaces the call. The
handler gets a `TimerContext` with the call's context as `ctx.context`. Calls run at most once a second, and one whose next
run would be after the year 9999 only runs once. If users may choose the interval, refuse those which make no sense.

## Dynamic registrations

Watches, buttons, dynamic commands and scheduled calls refer to handlers declared with `@plugin.handler`, by name, and
carry a context of JSON values: the bot keeps them across restarts without storing functions. Registrations whose
handler the plugin doesn't declare anymore, e.g. after renaming it, are dropped when the bot starts.

```python
@plugin.on(Message)
async def links(ctx: EventContext[Message]):
    sent = await ctx.reply("Here's a friendlier frontend: …")
    await sent.add_buttons({"🗑️": remove})
    ctx.watch(Edit, of=ctx.event, handler=links_edited, expires=timedelta(hours=1), context={"reply": sent.id})


@plugin.handler
async def links_edited(ctx: EventContext[Edit]):
    await ctx.room.message(ctx.context["reply"]).edit("Here's the updated one: …")


@plugin.handler
async def remove(ctx: ButtonContext):
    await ctx.message.redact()
```

- `ctx.watch(event_type, handler=, of=, rooms=, expires=, max_messages=, context=)` hands events to the handler until it
  expires, after a time or a number of new messages in its rooms: reactions to a message (`Reaction`, `of=`), edits of a
  message (`Edit`, `of=`, also those containing commands), messages relating to one (`Message`, `of=`, e.g. in its
  thread), or all events of the type in its rooms. `rooms` defaults to the room of `of`, or else the room of the command
  or event. Watching the same events with the same handler again replaces the watch. In the handler, `ctx.context` is
  the watch's context and `ctx.set_context()` replaces it for the following events. `ctx.unwatch()` and
  `ctx.watching()` take the event type, handler and `of`, all optional.
- `await sent.add_buttons({key: handler}, remove_clicks=True, context=)`: the bot reacts to its message with each key,
  and a user reacting with the same key calls the handler with a `ButtonContext` (`ctx.message`, `ctx.key`, `ctx.event`,
  `ctx.context`). With `remove_clicks`, the bot redacts the user's reaction afterwards, so the button can be clicked
  again, if its power level allows it.
- `ctx.notices(render, posted=)` keeps one notice per key, e.g. per link in a message, in step with the message's edits:
  `await notices.update(keys)` posts a notice for each new key (`await render(key)` returns its Markdown, `None` for
  none), keeps those of keys still there, edits notices of keys that are gone to show new ones, and redacts the rest.
  `notices.posted` (event ids by key) goes into the watch's context:

  ```python
  async def describe(link: str) -> str | None:
      return f"Roads? Where we're going, we don't need [roads]({link})."


  @plugin.on(Message)
  async def links(ctx: EventContext[Message]):
      notices = ctx.notices(describe)
      await notices.update(find_links(ctx.event.body))
      ctx.watch(Edit, of=ctx.event, handler=links_edited, context=notices.posted)


  @plugin.handler
  async def links_edited(ctx: EventContext[Edit]):
      notices = ctx.notices(describe, posted=ctx.context)
      ctx.set_context(await notices.update(find_links(ctx.event.body)))
  ```

- `ctx.commands.add(name, handler, help=, power_level=, rooms=, context=)` adds a command, whose handler takes arguments
  like those of declared commands and gets the context as `ctx.context`; `ctx.commands.remove(name)`,
  `ctx.commands.names()`.

## Files

- `ctx.files`: the plugin's folder in the data folder, created when it's first used, for files the plugin writes.
- `plugin.resource("wissen.txt")`: a file shipped with the plugin, next to its module. Plugin folders may be read-only,
  e.g. in a container image: plugins never write next to their code.

## Room upgrades

When a room is upgraded, the bot moves the plugin's commands, handlers and dynamic registrations restricted to the room to
its replacement, and translates room ids in the configuration. What the plugin keeps about the room in its data is moved
by its upgrade handler, whose messages about manual changes the bot posts in the new room:

```python
@plugin.on_room_upgrade
async def move_feeds(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    feeds = await ctx.data.get("feeds", {})
    if old_room_id in feeds:
        feeds[new_room_id] = feeds.pop(old_room_id)
        await ctx.data.set("feeds", feeds)
    return []
```

## Testing

`smith_api.testing.FakeBot` runs a plugin's handlers without a homeserver, keeping what it sends, its data, registrations
and scheduled calls in memory, e.g. for unit tests:

```python
from smith_api.testing import FakeBot

from plugins.portal.portal import Config, plugin


async def test_cake():
    bot = FakeBot(plugin, config=Config(), members={"!lab:aperture": {"@chell:aperture": "Chell"}})
    await bot.command("!cake chell 2", room_id="!lab:aperture", sender="@chell:aperture")
    assert bot.texts() == ["Chell, 2 slices"]
    await bot.react(bot.sent[0].event_id, "🍰", room_id="!lab:aperture", sender="@chell:aperture")
    assert await bot.data.get("promised") == 2
```

- `FakeBot(plugin, config=, data=, members=, power_levels=, user_id=, command_prefix=, timezone=, files=)`: `members`
  are the bot's rooms with their members' display names by user id, `data` the plugin's data to start with.
- `await bot.command(text, room_id=, sender=, reply_to=)`, `await bot.message(body, room_id=, sender=, relates_to=,
  reply_to=)`,
  `await bot.react(event_id, key, room_id=, sender=)` (clicking buttons), `await bot.edit(event_id, body, room_id=,
  sender=)` run the handlers like the bot: commands, events and watches. A `UserError` is posted as a notice, wrong
  arguments and missing power levels are answered, commands aren't run in rooms they aren't offered in, other exceptions
  are raised to the test.
- `await bot.run_timer(handler)`, `await bot.run_scheduled(now)` (the scheduled calls due at a time),
  `await bot.start()`, `await bot.stop()`, `await bot.upgrade_room(old_room_id, new_room_id)`.
- `bot.sent`: what the plugin sent (`text`, `notice`, `edits`, `current`, `redacted`, `reactions`, `image`, `ref`),
  `bot.texts(room_id)`: the current texts of those not redacted. `bot.watches`, `bot.buttons`, `bot.scheduled`,
  `bot.dynamic_commands`, `bot.left`, `bot.upgrades`; `bot.room_names`, `bot.invited`, `bot.profiles`, `bot.aliases` and `bot.images` set what
  room names, invited members, `ctx.users.profile()`, room addresses and `ctx.fetch_image()` find. `bot.messages`: the
  messages and commands sent to the plugin by event id, as edited, which `ctx.room.read_message()` finds besides what the
  plugin sent.
- Watches end when they expire, not after a number of messages, and fuzzy matching of names isn't available.

## Moving from the old interface

The old interface was removed in 1.0.0, and the bot doesn't run on matrix-nio anymore: a plugin importing `core.plugin`
(or `core.bot_commands`, `core.chat_functions`, `core.timer`, `core.membership`) or matrix-nio (`nio`) is skipped with
`Skipping plugin {name} in {folder}: it imports {module}, it's written for ...`. To update it, replace what it uses
with its counterpart in `smith_api`; the bundled plugins rewritten for v0.1.0 (e.g. [songlinks](../plugins/songlinks/songlinks.py),
[dates](../plugins/dates/dates.py)) are examples. The rewritten plugin can take over its data and the state of its dynamic
registrations, see below.

| Old interface | smith_api |
|---|---|
| `plugin = Plugin(name, category, description)` | `plugin = Plugin(name, category=, description=)` |
| `plugin.add_command(command, method, help_text, room_id, power_level)` | `@plugin.command(name, rooms=, power_level=)`, help from the docstring |
| `add_command(..., command_type="dynamic")`, `del_command` | `ctx.commands.add()`, `ctx.commands.remove()` |
| `command.args`, `command.command`, `command.event.sender` | `ctx.args` (or parameters of the handler), `ctx.command`, `ctx.sender.id` |
| `command.room.room_id`, `command.room.display_name` | `ctx.room.id`, `ctx.room.name` |
| `respond_notice`, `respond_message` | `await ctx.reply(text)`, `await ctx.reply(text, notice=False)` |
| `send_notice`, `send_message` | `await ctx.send(room_id, text, notice=…)` |
| `expanded_message`, `link_previews`, `mention_room`, `mention_users`, `delay`, `markdown_convert`, `msgtype` | `expanded=`, `link_previews=`, `mention_room=`, `mentions=`, `delay=`, `markdown=`, `msgtype=` |
| `replace_notice`, `replace_message` | `await sent.edit(text)` |
| `redact_message`, `send_reaction` | `await sent.redact()`, `await sent.react(key)` |
| `add_buttons`, `del_buttons`, `get_buttons` | `await sent.add_buttons()`, `await sent.remove_buttons()`, `sent.buttons()` |
| `add_hook("m.room.message" \| "m.reaction" \| "m.replace", method, room_id_list)` | `@plugin.on(Message \| Reaction \| Edit, rooms=)` |
| `add_hook(..., event_ids=, hook_type="dynamic", expires_after=, expires_after_messages=)`, `set_hook_context`, `has_hook`, `del_hook` | `ctx.watch(..., of=, expires=, max_messages=, context=)`, `ctx.set_context()`, `ctx.watching()`, `ctx.unwatch()` |
| `add_timer(method, frequency=timedelta)`, `"daily"`, `"weekly"` | `@plugin.every()`, `@plugin.daily()`, `@plugin.weekly()` |
| `add_timer(..., timer_type="dynamic")`, `has_timer_for_method`, `del_timer` | `ctx.schedule.every()`/`.at()`, `ctx.schedule.scheduled()`, `ctx.schedule.cancel()` |
| `add_room_upgrade_handler` | `@plugin.on_room_upgrade` |
| `add_config`, `read_config` | `Plugin(config=Config)`, `ctx.config` |
| `doc_url` | `doc_url` in the configuration file, as before |
| `store_data`, `read_data`, `clear_data`, `backup_data` | `ctx.data.set()`, `.get()`, `.delete()`, `.backup()` |
| `get_user_power_level` | `await ctx.room.power_level(user_id)` |
| `command.client.user_id`, `plugin.command_prefix` | `ctx.bot.user_id`, `ctx.bot.command_prefix` |
| files next to the plugin's code | `plugin.resource()` to read, `ctx.files` to write |
| `is_user_in_room`, `get_mx_user_id` | `await ctx.users.find(room_id, name, strictness=, fuzziness=)`, a `Member` with `id`, `display_name` |
| `link_user`, `link_user_by_id` | `(await ctx.users.find(...)).link()`, `(await ctx.room.member(user_id)).link()`, `await ctx.sender.link()` |
| `is_user_id_in_room`, `client.joined_members()` | `await ctx.room.member(user_id)`, `await ctx.room.members()` |
| `client.get_profile()` | `await ctx.users.profile(user_id)`, raising `MatrixRequestError` (e.g. `status` 404) |
| `client.rooms`, `client.user_id`, `is_ratelimited`, `core.version.VERSION` | `ctx.bot.rooms()`, `ctx.bot.is_in_room()`, `ctx.bot.user_id`, `ctx.bot.rate_limited`, `ctx.bot.version` |
| `command.plugin_loader.get_plugins()` (help) | `ctx.bot.plugins()` |
| `MatrixRoom.room_version`, `member_count`, `encrypted` | `ctx.room.version`, `ctx.room.member_count`, `ctx.room.encrypted` |
| `get_connected_servers`, `get_users_on_servers`, `get_rooms_for_server` | `ctx.federation.servers(room_ids)`, `.users_on(servers, room_ids)`, `.rooms_on(server)` |
| `send_image`, `fetch_image_from_url` | `await ctx.send_image(room_id, image, caption=)`, `await ctx.fetch_image(url)` |
| `update_notices` | `ctx.notices(render, posted=)` and `await notices.update(keys)` |
| `command.plugin_loader.room_upgrader.request()`, `core.membership.leave`, `client.room_forget()`, `core.roommap.resolve` | `await ctx.request_room_upgrade(old, new)`, `await ctx.leave_room(room_id, forget=)` (`Plugin(..., privileged=True)`), `ctx.bot.resolve_room(room_id)` |

Data stored by the old interface is read by a plugin rewritten for `smith_api` as version 1 of its data. The state of its
dynamic registrations (`<name>_state.json`) isn't read by the bot: it's kept as `<name>_state.json.old`. A plugin takes
over what it stands for, e.g. the rooms a feature was turned on in with dynamic hooks, with a handler declared with
`@plugin.on_old_state`. It's run once, when the bot starts and finds the old state, before the start handlers, and gets
an `OldState`; the old state is set aside afterwards. If the handler raises an exception, the plugin is unloaded and the
old state is kept for the next start:

```python
@plugin.on_old_state
async def enabled_rooms(ctx: Context, state: OldState):
    await ctx.data.set("rooms", state.hook_rooms("m.room.message", "songlinks_message"))
```

- `state.hooks`: the dynamic hooks, `OldHook` with `event_type` (`m.room.message`, `m.reaction`, `m.replace`), `handler`
  (the name of the function they called), `rooms`, `event_ids` and `context` (what `set_hook_context()` kept, by event id)
- `state.commands`: the dynamic commands, `OldCommand` with `name`, `handler`, `help`, `power_level` and `rooms`
- `state.timers`: the timers, `OldTimer` with `name`, `handler`, `frequency`, `last_run` and `dynamic`
- `state.hook_rooms(event_type, handler)`: the rooms of the hooks of an event type calling a function

Rooms are translated to their replacements after room upgrades. The functions aren't imported, as they may not exist
anymore. `await bot.old_state(state)` runs the handlers in tests with `FakeBot`.
