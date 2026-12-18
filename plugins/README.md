# Plugins
New plugins are written with the plugin interface `smith_api`, see [docs/PLUGINS.md](../docs/PLUGINS.md). The interface
described below (`core.plugin.Plugin`) is deprecated: it keeps working until it's removed in a later release, announced in
[docs/BREAKING.md](../docs/BREAKING.md), and plugins using it are loaded with a warning.

## Included Plugins
Note: automatic loading of plugins can be configured by allow- and denylist in the bot's configuration.  
- `cashup`: settle expenses among a group ([README.md](cashup/README.md)) (Contributed by [JimmyPesto](https://github.com/JimmyPesto/nio-smith)) **Deprecated**, will be removed in a future release.
- `coingecko`: fetch market data for crypto currencies ([README.md](coingecko/README.md)) (Contributed by [Eulentier161](https://github.com/Eulentier161)) **Deprecated**, will be removed in a future release.
- `dates`: stores dates and birthdays, posts reminders ([README.md](dates/README.md))
- `echo`: echoes back text following the command. ([README.md](echo/README.md))
- `federation_status`: Checks federation-status of all connected homeservers ([README.md](federation_status/README.md))
- `friendly_frontends`: posts links to privacy-friendly frontends for links to X, YouTube, Instagram and others ([README.md](friendly_frontends/README.md))
- `help`: lists all available plugins. If called with a plugin as parameter, lists all available commands ([README.md](help/README.md))
- `manage_bot`: Various commands to manage the bot interactively. ([README.md](manage_bot/README.md))
- `meter`: Plugin to provide a simple, randomized meter ([README.md](meter/README.md))
- `oracle`: predicts the inevitable future (german, sorry) ([README.md](oracle/README.md))
- `pick`: Pick a random item from a given list of items. ([README.md](pick/README.md))
- `projects`: Register projects, collect ideas for them and vote on the ideas, synced with a repository's issues ([README.md](projects/README.md))
- `projects_new`: Alternative to `projects` with the same commands, not loaded with the sample configuration: deny `projects` instead to use it ([README.md](projects_new/README.md))
- `quote`: Store conversations as quotes to be displayed later. ([README.md](quote/README.md))
- `roll`: Roll one or more dice. The trigger is 'roll'. ([README.mde](roll/README.md))
- `rss`: Subscribe rooms to RSS and Atom feeds and post their new items. ([README.md](rss/README.md))
- `sample`: Collection of several sample commands showing the plugin interface `smith_api`, also a plugin template. ([README.md](sample/README.md)) Not loaded with the sample configuration, remove it from `plugins.denylist` to try it.
- `sonarr`: Provides commands to query sonarr's API. ([README.md](sonarr/README.md)) **Deprecated**, will be removed in a future release.
- `spruch`: Posts a random quote by more or less famous persons. (german, sorry) ([README.md](spruch/README.md))
- `translate`: Provide translations of all room-messages via Google Translate ([README.md](translate/README.md))
- `uptimerobot`: Monitor UptimeRobot status pages, post outages and recoveries and an overview of their status. ([README.md](uptimerobot/README.md))
- `wiki`: Lookup keywords in various online encyclopedias. ([README.md](wiki/README.md))
- `wissen`: Post a random or specific entry of the database of useless knowledge. (german, sorry) ([README.md](wissen/README.md))
- `xkcd`: Post an xkcd-comic as image or url. ([README.md](xkcd/README.md))

## Included plugins' 3rd party requirements
Each plugin lists them in its `requirements.txt`. Plugins whose requirements aren't installed are skipped on start.
- `coingecko`:
  - [pycoingecko](https://pypi.org/project/pycoingecko/)
- `dates`:
  - [dateparser](https://pypi.org/project/dateparser/) to allow for almost arbitrary input format of dates
- `federation_status`:
  - [cryptography](https://pypi.org/project/cryptography/) to read the expiry dates of certificates, also expired ones
  - [dnspython](https://pypi.org/project/dnspython/) to look up the SRV records of homeservers
- `friendly_frontends`:
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)
- `gamedetails`:
  - [requests](https://pypi.org/project/requests/) to query game databases
  - [howlongtobeatpy](https://pypi.org/project/howlongtobeatpy/) for HowLongToBeat (optional, without it these
    details show n/a)
- `projects_new`:
  - [aiohttp](https://pypi.org/project/aiohttp/) to query the repositories' APIs
- `rss`:
  - [feedparser](https://pypi.org/project/feedparser/) to read RSS and Atom feeds
- `sonarr`:
  - [requests](https://pypi.org/project/requests/) to query sonarr's API
  - [humanize](https://pypi.org/project/humanize/)
  - [python-dateutil](https://pypi.org/project/python-dateutil/)
- `songlinks`:
  - [requests](https://pypi.org/project/requests/) to query musiclink.one
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)
- `translate`:
  - [freetranslate](https://pypi.org/project/freetranslate/) to provide language detection and translation
- `wiki`:
  - [wikipedia](https://pypi.org/project/wikipedia/) to interact with wikipedia
- `xkcd`:
  - [requests](https://pypi.org/project/requests/) to query xkcd's JSON API
- `youtube`:
  - [requests](https://pypi.org/project/requests/) to query YouTube's API
  - [humanize](https://pypi.org/project/humanize/)
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)

## Plugins can
- ✔ use (almost) arbitrary python-code
- ✔ be supplied inside their own directory (e.g. `plugins/sample/sample.py`)
- ✔ send room-messages
- ✔ replace (edit) their sent messages
- ✔ hook into to received room-messages
- ✔ send reactions to specific messages
- ✔ hook into to received reactions
- ✔ offer buttons, reactions calling a method when a user clicks them
- ✔ add multiple commands (with required power levels) 
- ✔ limit commands to certain rooms
- ✔ use built-in persistent storage
- ✔ request creation of a backup of the currently stored plugin data
- ✔ automatically be supplied with config-values from plugin-specific config-files at startup
- ✔ register timers for method execution at custom intervals or at the start of each:
    - week,
    - day or
    - hour
- ❌ not hook into other room-events (yet)

## Concurrency
Commands, hooks and timers of different plugins run concurrently. Those of the same plugin run one after another, so a
plugin doesn't need to protect its data against itself. A timer isn't started again while it is still running.  
This only works while a plugin is waiting using `await`. Blocking calls, e.g. `requests.get()`, still block the whole
bot - consider running them using `await asyncio.to_thread(...)`.

## Plugins must
- ✔ use async
- ✔ instantiate `core.plugin.Plugin` as `plugin`
- ✔ be uniquely named and use this name as
  - directory-name (`plugins/sample/`)
  - file-name (`plugins/sample/sample.py`)
  - plugin-name when instantiating `Plugin`: `plugin = Plugin("sample", "General", "Just a simple sample.")`
- ❌ not use `time.sleep()` - please use `asyncio.sleep()` instead

## Plugins should
- ✔ handle exceptions themselves (they will eventually be caught by the bot, but will produce error logs)
- ✔ use [type hints](https://docs.python.org/3/library/typing.html)
- ✔ adhere to [PEP 8](https://www.python.org/dev/peps/pep-0008/) (except for
[maximum-line-length](https://www.python.org/dev/peps/pep-0008/#maximum-line-length) - anything up to 160 is fine by
 me)
- ✔ be formatted with `black -l 160` (See [black](https://pypi.org/project/black/) for details)
- ✔ contain a README.md in their directory for a detailed description about
    - their intended use,
    - usage of commands and
    - additional requirements.

## Plugin file structure
- 📂 `plugins/<pluginname>/`: folder holding anything related to the plugin  
  - `<pluginname>.py`: the actual python code of the plugin
  - `<pluginname>.yaml`: optional configuration file of the plugin
  - `<pluginname>.sample.yaml`: optional sample configuration file of the plugin
  - `<pluginname>.json`: (autogenerated) file to store any data stored by `store_data`
  - `<pluginname>.json.bak.<timestamp>`: backup-file created by calling `backup_data` - NO automatic backups as of now
  - `<pluginname>_state.json`: (autogenerated) current state of the plugin, used to store e.g. dynamic timers
  - `README.md`: optional documentation of the plugin  
  - `requirements.txt`: external modules required by the plugin

Additional files may be placed in the plugin's directory (e.g. an external database queried by the plugin's code).

## Plugin Interface
The class `Plugin` of the old interface provides the following methods. The [sample plugin](sample/sample.py) shows the
new interface `smith_api` instead, [docs/PLUGINS.md](../docs/PLUGINS.md) maps these methods to it.  
Please be advised that the plugin interface is about to change in future releases.

### Commands
- `add_command`: define
    - a command word,
    - the method called when the command is encountered,
    - a short helptext and
    - an optional list of rooms the command is valid for
- `del_command`: remove a previously added command (only if command_type=="dynamic")

### Interactions
#### Messages
- `replace_message`: replace (edit) a previously sent message
- `replace_notice`: replace (edit) a previously sent notice
- `respond_message`: respond to a command with a message
- `respond_notice`: respond to a command with a notice (also called "bot message")
- `send_message`: send a message to a room
- `send_notice`: send a notice (also called "bot message") to a room

All of them accept `link_previews=False` to ask clients not to show previews of the links in the message
([MSC4095](https://github.com/matrix-org/matrix-spec-proposals/pull/4095)). Clients that don't support it yet still show
them.

Users linked in a message, e.g. with `link_user`, are mentioned ([MSC3952](https://github.com/matrix-org/matrix-spec-proposals/pull/3952)):
clients notify them, unless it's a notice. `mention_users=False` keeps the links without mentioning anyone, e.g. for
quotes. `mention_room=True` mentions the whole room, notifying all its members.

`is_ratelimited` tells whether the homeserver has rate-limited the bot's messages within the last minute, e.g. to leave out
optional edits.

#### Reactions
- `send_reaction`: react to a specific event, returns the reaction's event_id

#### Buttons
- `add_buttons`: offer buttons on an event: the bot reacts to it with each button's key (e.g. `⏸`), and when a user
  reacts with the same key, in the same room, the button's method `(client, room_id, event_id, key, sender)` is called.
  Afterwards, the bot removes the user's reaction, so the button can be clicked again (`remove_clicks=False` keeps it).
  That needs a power level allowing to redact other users' events (moderator, by default): if the homeserver refuses,
  the bot logs it once and doesn't try again in that room for an hour. Buttons are kept across restarts.
- `del_buttons`: remove an event's buttons, or some of them, and the bot's reactions offering them
- `get_buttons`: the keys of the buttons offered on an event

#### Deletion
- `redact_event`: Redact (delete) an event (e.g. a message, notice or reaction)

#### Other
- `get_mx_user_id`: given a displayname and a command, returns a mx user id
- `get_user_power_level`: get the power level of a user in a room, including the creators of version 12 rooms
- `is_user_in_room`: checks if a given displayname is a member of the current room
- `is_user_id_in_room`: checks if a given userid is a member of the current room
- `link_user`: given a displayname, returns a link to the user (rendered as userpill in [Element](https://element.io))
- `link_user_by_id`: given a userid, returns a link to the user (rendered as userpill in [Element](https://element.io))
- `get_connected_servers`: Get a list of connected servers for a list of rooms. Returns all connected servers if room_id_list is empty.
- `get_rooms_for_server`: Get a list of rooms the bot shares with users of the given server.
- `get_users_on_servers`: Get a list of users on a specific homeserver in a list of rooms. Returns all known users if room_id_list is empty.

### Room upgrades
- `add_room_upgrade_handler`: register a method `(client, old_room_id, new_room_id)` which moves the plugin's data to the
  replacement of an upgraded room. It may return a list of messages about things to be checked manually, and may be called
  more than once for the same rooms. Only needed for data tied to rooms: room restrictions of commands and hooks are moved
  by the bot, and `read_config` replaces the ids of upgraded rooms.

### Data persistence
- `store_data`: persistently store data for later use
- `read_data`: read data from store
- `clear_data`: clear stored data
- `backup_data`: create a backup copy of the currently stored plugin data in `<pluginnname>.json.bak.<timestamp>` 

### Configuration
- `add_config`: define
    - a config_item to look for in `<plugin_name>.yaml`
    - an optional default_value
    - if the value is required (must be in configuration or have a default value)
- `read_config`: read a config_item, either returning the value found in the configuration file or the default_value,
  if supplied

### Hooks
- `add_hook`: define
    - an event type to be hooked into
        - "m.room.message": normal text messages sent to rooms
        - "m.reaction": reactions to room messages
        - "m.replace": edits of room messages, see [Edits](#edits)
    - the method called when the event is encountered,
    - an optional list of rooms the hook is valid for
    - an optional list of event ids the hook is valid for, e.g. to only receive reactions to specific messages
    - an optional `expires_after` (`datetime.timedelta`) for the event ids of dynamic hooks: they're removed from the hook
      after that time. Adding an event id again replaces its expiration
    - adding a hook for the same event type and method again adds the rooms and event ids to the existing hook. A hook
      without rooms (or event ids) is valid for all of them, and stays so
- `del_hook`: remove a previously added hook (only if hook_type=="dynamic"), or only the given rooms (`room_id_list`) or
  event ids (`event_ids`). The hook is removed with the last of them
- `has_hook`: check if there is a hook for an event type and method, optionally for all given rooms and event ids
- `set_hook_context`: store data about a message for an "m.replace"-hook, see [Edits](#edits)

#### Edits
"m.replace"-hooks receive the edits of messages, e.g. to correct the bot's answer to a link when the link is corrected.
Their method is called with `(client, room_id, edit, context)`:
- only for edits by the sender of the edited message, not for those of the bot itself
- only for messages up to `expires_after` old, an hour (`DEFAULT_REPLACE_LIFETIME`) if not given. With event ids, these
  expire after that time, too, if the hook is dynamic
- hooks with event ids receive the edits of these messages only, hooks without them the edits of all messages in their
  rooms, except of those containing commands after the edit, like "m.room.message"-hooks. Edits of messages they haven't
  stored a context for, e.g. because they haven't answered them, only if the message has been the most recent one in the
  room when the edit arrived, not counting the bot's own (unknown for messages from before the bot's start)
- `core.chat_functions.get_new_content(edit)` returns the message's new content, e.g. its `body`, and
  `get_replaced_event_id(edit)` the id of the edited message
- `context` is what has been stored for the edited message with `set_hook_context("m.replace", method, event_id, context)`
  (anything jsonpickle can store, None to remove it), None if nothing. It's kept until the hook's lifetime has passed since
  it's been stored first, or the event id is removed from the hook, with dynamic hooks across restarts. The bot's answer
  to a message is a typical context.
- `update_notices` keeps one notice per key, e.g. per link in a message, in line with the keys of the edited message:
  it edits the notices of keys that are gone to show the new ones, and redacts those left over. Returns the notices by
  key, to be stored as the context

A plugin's methods run one after another, so the method handling an edit runs after the one handling the message has
finished, and finds the context stored by it.

### Timers
- `add_timer`: define
    - the method to be called
    - the frequency, in which the method is to be called, either as
        - datetime.timedelta,
        - str: "weekly" (Mondays at midnight), "daily" (at midnight), "hourly" (at the start of each hour), in the bot's
          time zone (option `timezone`), or
        - None: about every 30 seconds
    - A timer runs right away the first time. A timer that was due while the bot was down runs once after the start, a
      timer raising an exception is tried again after 30 seconds.
- `del_timer`: remove a previously added timer (only if `timer_type=="dynamic"`)
- `has_timer_for_method`: check if a timer for the given method exists

## Configuration
Plugins can read additional configuration options from the file `plugins/<pluginname>/<pluginname>.yaml`.  
Any configuration item that is to be used within the plugin has to be defined by `add_config()` first. It's value can 
then be read at anytime by calling `read_config()`.  

## Documentation URL for each individual plugin
If present in `<pluginname>.yaml`, the configuration item `doc_url` will automatically be read and used by the 
output of `help`. This happens internally, so there is no need to define `add_config("doc_url")` in the actual 
plugin code.
