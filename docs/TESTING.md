Testing
===

Tests of the bot's basic functionality and of the included plugins, run against two local Synapse instances.
Run them before every release. Part of them is scripted in [`tests/release_tests.py`](../tests/release_tests.py), see
[Scripted tests](#scripted-tests); the rest is done manually with a client.

**Keep this file up to date**: when functionality is added or changed, add or adjust the matching tests in the same
commit, in `tests/release_tests.py` too if it can be checked there.

## Test environment

Two homeservers are needed. Several features only show up across servers: federation, invites from other servers
where the room summary isn't available, and room upgrades of rooms created on another server.

| Homeserver | Server name      | Client API (HTTP)       | Federation (TLS)  | Accounts                                   |
|------------|------------------|-------------------------|-------------------|--------------------------------------------|
| hs1        | `localhost:8481` | `http://localhost:8081` | `localhost:8481`  | `@bot`, `@alice` (botmaster), `@carol`     |
| hs2        | `localhost:8482` | `http://localhost:8082` | `localhost:8482`  | `@bob`                                     |

Everything lives outside the repository, in `~/nio-smith-test/` (adjust as needed).

### Setup with `tests/testenv.py`

`tests/testenv.py` does everything described in the following sections up to [Clients](#clients): it installs a
pinned Synapse version, configures both homeservers, registers the accounts, configures the bot and copies the
plugins. Run it with the bot's virtualenv, from the repository:

```shell
.venv/bin/python tests/testenv.py setup     # once, or again to complete or update the environment
.venv/bin/python tests/testenv.py start     # copies the current plugins, starts both homeservers and the bot
.venv/bin/python tests/testenv.py command   # prints the command running the scripted tests against it
.venv/bin/python tests/testenv.py stop
```

`setup` keeps existing accounts, rooms, plugin data and sessions, and can be run on an environment set up manually.
`--dir` and the port options (`--help`) allow several environments side by side, e.g. to try a setup from scratch
without touching the usual one. The Synapse version is pinned (`SYNAPSE_VERSION` in the script, or
`--synapse-version`), as newer ones may change defaults the tests rely on: raise it after checking.

Configure the plugins needing room ids or credentials (see [Bot setup](#bot-setup)) by hand. When changing the
setup, change both the script and the description below.

### Synapse setup

```shell
mkdir -p ~/nio-smith-test && cd ~/nio-smith-test
python3 -m venv synapse-venv
synapse-venv/bin/pip install matrix-synapse==1.166.0  # the version in tests/testenv.py

for i in 1 2; do
  mkdir -p hs$i
  synapse-venv/bin/python -m synapse.app.homeserver --server-name localhost:848$i \
    --config-path hs$i/homeserver.yaml --data-directory hs$i --generate-config --report-stats=no
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=localhost \
    -keyout hs$i/tls.key -out hs$i/tls.crt
done
```

In each `hs<i>/homeserver.yaml`, replace the generated `listeners` and `trusted_key_servers` and add the rest (here
for hs1, use `8482`/`8082` and `hs2` for hs2):

```yaml
listeners:
  # client API for the bot and test clients, plain HTTP
  - port: 8081
    bind_addresses: ['127.0.0.1', '::1']
    type: http
    tls: false
    x_forwarded: false
    resources:
      - names: [client]
        compress: false
  # federation, the server name's port, TLS with a self-signed certificate
  - port: 8481
    bind_addresses: ['127.0.0.1', '::1']
    type: http
    tls: true
    resources:
      - names: [federation]
        compress: false

tls_certificate_path: "hs1/tls.crt"
tls_private_key_path: "hs1/tls.key"
# the servers federate with each other over localhost using self-signed certificates
federation_verify_certificates: false
# localhost resolves to both addresses, Synapse drops any not allowed here and then fails with "DNS lookup failed"
ip_range_whitelist: ['127.0.0.1', '::1']
# only federate with each other
federation_domain_whitelist: ['localhost:8481', 'localhost:8482']
trusted_key_servers: []
suppress_key_server_warning: true
# each run of the scripted tests invites the test users again, by default a user may receive 5 invites in a row, then
# one every ~5 minutes. Don't raise the limits for joins (rc_joins) and messages (rc_message): the bot has to cope with
# them, and the tests should show it does.
rc_invites:
  per_room: {per_second: 10, burst_count: 1000}
  per_user: {per_second: 10, burst_count: 1000}
  per_issuer: {per_second: 10, burst_count: 1000}
```

Both generated log configs (`hs<i>/localhost:848<i>.log.config`) write to `~/nio-smith-test/homeserver.log`. Change
`filename` to `hs<i>/homeserver.log` (absolute path) to keep the logs apart.

Start both, in `~/nio-smith-test`, each in its own terminal (stop them with `Ctrl+C`, the pid file is only written
when daemonized):

```shell
synapse-venv/bin/python -m synapse.app.homeserver --config-path hs1/homeserver.yaml
synapse-venv/bin/python -m synapse.app.homeserver --config-path hs2/homeserver.yaml
```

Register the accounts:

```shell
synapse-venv/bin/register_new_matrix_user -c hs1/homeserver.yaml -u bot   -p bot   --no-admin http://localhost:8081
synapse-venv/bin/register_new_matrix_user -c hs1/homeserver.yaml -u alice -p alice --no-admin http://localhost:8081
synapse-venv/bin/register_new_matrix_user -c hs1/homeserver.yaml -u carol -p carol --no-admin http://localhost:8081
synapse-venv/bin/register_new_matrix_user -c hs2/homeserver.yaml -u bob   -p bob   --no-admin http://localhost:8082
```

To reset, stop the servers and delete `hs1/` and `hs2/` (except `homeserver.yaml`, the signing key and the TLS files),
plus the bot's `store/` and `bot.db`.

### Clients

For alice, bob and carol, use a client that supports encryption and emoji verification, e.g. Element Web or Desktop
with custom homeservers `http://localhost:8081` and `http://localhost:8082`. Use separate browser profiles or
private windows to be logged in as several users at once.

### Bot setup

The tests run on a copy of the plugins directory, so that test data and configuration don't end up in the working
tree:

```shell
cd ~/nio-smith-test
rsync -a --delete --include '*.sample.yaml' --exclude '*.json' --exclude '*.json.bak.*' --exclude '*.yaml' \
  ~/PycharmProjects/nio-smith/plugins/ plugins/
for f in plugins/*/*.sample.yaml; do cp -n "$f" "${f%.sample.yaml}.yaml"; done
cp ~/PycharmProjects/nio-smith/sample.config.yaml config.yaml
```

Run the rsync again after every code change: it keeps test data and configuration, but updates the code.

`config.yaml`:
- `matrix.user_id: "@bot:localhost:8481"`, `user_password: "bot"`, `homeserver_url: http://localhost:8081`
- `matrix.botmasters: ["@alice:localhost:8481"]`
- `logging.level: DEBUG` during the first run after changes to core functionality, `INFO` otherwise
- `storage.database_filepath: "bot.db"`, `store_filepath: "./store"`

Plugin configuration (in `plugins/<plugin>/<plugin>.yaml`), once the test rooms exist:
- `manage_bot`: `manage_bot_rooms: [<id of the admin room>]`
- `quote`: `manage_quote_rooms: [<id of the admin room>]`
- `xkcd_comic`: `room_list: [<id of the main room>]`
- plugins needing API keys or accounts (`sonarr`, `youtube`, `songlinks`, `gamedetails` with PCGamingWiki
  credentials and, optionally, IsThereAnyDeal): configure them if credentials are at hand, otherwise test that they
  are skipped cleanly (see [Startup](#startup)) and note the untested plugins in the release notes.

Start the bot from the repository with the test configuration and plugins:

```shell
cd ~/nio-smith-test
~/PycharmProjects/nio-smith/.venv/bin/python ~/PycharmProjects/nio-smith/main.py config.yaml plugins
```

The bot's working directory must be `~/nio-smith-test`, as `bot.db` and `store/` are relative to it.

### Rooms

| Room      | Created by | Members                    | Encrypted | Purpose                                              |
|-----------|------------|----------------------------|-----------|------------------------------------------------------|
| main      | alice      | alice, bob, carol, bot     | yes       | most command and plugin tests, federated             |
| plain     | alice      | alice, bot                 | no        | unencrypted messages, images                         |
| admin     | alice      | alice, bot                 | yes       | `manage_bot` and quote management                    |
| bob-room  | bob (hs2)  | bob, alice, bot            | yes       | room on the other server, room upgrades across servers |

In main, give carol power level 0 and bob power level 50. Synapse creates rooms of version 12 by default: alice, as
the creator, has an infinite power level and must not be listed in the power levels (creating the room with her in
`users` fails with `Creator user ... must not appear in content.users`).

For the room upgrade tests, create an additional room `upgrade` (alice, bob, bot) with room version 11 (via the API:
`"room_version": "11"` in `createRoom`, or Element's devtools), so it can be upgraded to 12.

Commands below use the default prefix `!c`.

## Scripted tests

`tests/release_tests.py` logs in alice, carol and bob as encrypted clients (their stores are kept in `clients/`),
creates its own rooms on each run and checks the bot's answers. It covers invites and direct chats, commands in
encrypted, unencrypted, direct and federated rooms, fuzzy matching, power levels, the plugins without external
accounts (except `translate` and `friendly_frontends`), a room upgrade from version 11 to 12 and the decryption of
everything the bot sends. With the servers and the bot running (`tests/testenv.py command` prints this command with
the environment's ports):

```shell
cd ~/nio-smith-test
~/PycharmProjects/nio-smith/.venv/bin/python ~/PycharmProjects/nio-smith/tests/release_tests.py
```

It takes about 5 minutes, as some checks have to wait for timers (deferred invite rejection, date reminders), and
exits with 1 if a check failed. Options (`--help`) allow other server names, ports and command prefixes. The test
users' sessions are kept in `clients/`, so that repeated runs don't hit the homeserver's rate limit for logins.

The script matches replies by time, as the bot doesn't mark its answers as replies: a timer posting in the same room
at the same moment can make a check fail. Run a failed check again manually before treating it as a bug.

Tests below that are covered by the script are marked *(scripted)*, all others have to be done manually.

## Automated checks

- [ ] `.venv/bin/python -m pip install -r requirements.txt` (and all `plugins/*/requirements.txt`) in a fresh
      virtualenv of the oldest supported Python version (see README: Debian stable's), then `pip check`
- [ ] `.venv/bin/python -m compileall -q main.py core plugins` reports no errors
- [ ] `.venv/bin/python -m black --check .` passes
- [ ] `requirements.txt`, `pyproject.toml` and `docs/requirements.txt` agree on versions and caps

## Core

### Startup
- [ ] Fresh start (empty `store/`, no `bot.db`): the bot logs in, uploads device keys, logs
      `Uploaded new cross-signing keys` and `Signed the bot's device`, then `Logged in as @bot:localhost:8481`
- [ ] Every plugin not on the denylist logs `Loaded plugin <name>:` with its commands, hooks and timers. `sample` is
      skipped because of the denylist.
- [ ] A plugin with a missing required config item (e.g. `sonarr.yaml` removed) logs
      `Error importing <plugin> due to missing configuration items. Skipping.`, the rest starts normally
- [ ] A plugin with a missing requirement (e.g. uninstall `xkcd` temporarily) logs
      `Skipping plugin xkcd_comic, module xkcd is missing...`, the rest starts normally
- [ ] `plugins.allowlist: [echo, help]` loads only those, the others log `hasn't been allowed by configuration`
- [ ] Restart with existing store: no full-state sync of all rooms, no new cross-signing keys, rooms and settings are
      still known, encrypted messages sent while the bot was down are decrypted after the restart
- [ ] `Ctrl+C` and `kill -TERM` log `Received SIGINT/SIGTERM, stopping sync and exiting...` and exit cleanly

### Invites
- [ ] *(scripted)* alice (botmaster) invites the bot to a room: the bot joins
- [ ] *(scripted)* carol (not a botmaster) invites the bot to a group room: rejected without joining (log:
      `Rejecting invite ... due to unauthorised invite`). With `room_upgrades.follow: true` the rejection is deferred
      by 60s (the room might turn out to be the replacement of an upgraded room) and done with the next sync, so it
      takes 60-90s
- [ ] *(scripted)* carol starts a direct chat with the bot: the bot joins
- [ ] *(scripted)* bob (other server, not a botmaster) starts a direct chat with the bot: the bot joins (the room summary may not
      be available, log: `joining to verify that it is a direct chat`)
- [ ] *(scripted)* carol starts a "direct chat" with the bot and bob at once: the bot doesn't stay (rejected, or leaves within ~10s)
- [ ] carol invites a third user into an existing direct chat with the bot: the bot leaves after the next check
- [ ] With `botmasters: []` anyone's invite to a group room is accepted
- [ ] *(scripted, from the second run in a row on)* Several invites at once hit the homeserver's join rate limit
      (Synapse: 10 in a row): the bot logs `Ratelimit hit trying to join ...` and joins after waiting, no invite is lost
- [ ] A leave hitting the rate limit (e.g. many unauthorised direct chats at once) is retried the same way; if it
      still fails, `Could not leave ...` is logged as an error

### Commands
- [ ] *(scripted)* `!c echo hello` in main replies `hello`
- [ ] *(scripted)* Unknown command `!c doesnotexist` is silently ignored (no reply, no error in the log)
- [ ] *(scripted)* Fuzzy matching: `!c ehco hello` runs `echo`
- [ ] *(scripted)* Several commands in one message, separated by an empty line, are all run
- [ ] *(scripted)* Edits of commands (`* ...`) and the bot's own messages don't trigger commands
- [ ] *(scripted)* Power levels: carol (PL 0) runs `!c date_del x` → `Required power level for command date_del x not met`.
      bob (PL 50, on the other server) can run it: the bot reacts with ❌ (no such date) instead.
- [ ] Room restrictions: `manage_bot` commands are ignored outside the admin room
- [ ] *(scripted)* Commands work in encrypted and unencrypted rooms, and in rooms on the other server (bob-room)
- [ ] A plugin exception (e.g. temporarily add `raise Exception` to `echo`) is logged as
      `Plugin failed to catch exception caused by echo:`, the bot keeps running and answers other commands
- [ ] A slow command (e.g. `!c gd <title>` with an expired curator cache) doesn't block other plugins' commands

### Encryption and verification
- [ ] *(scripted)* Messages from alice, bob (other server) and carol in encrypted rooms are decrypted and answered
- [ ] A new device of a user joining an encrypted room later gets the room keys (log in as carol in a second client,
      `!c echo` from there)
- [ ] In a direct chat, alice verifies the bot by emoji: emoji appear, match, the bot logs
      `has verified the bot with their device`, the client shows the bot as verified
- [ ] Verification is refused outside direct chats (log: `Refusing verification by ... not a direct chat`)
- [ ] bob verifies the bot from the other server
- [ ] Cancelling a verification from the client is logged (`cancelled the verification`) and leaves no stale state:
      a new verification works
- [ ] `replace_cross_signing_keys: true` with existing keys (e.g. after logging in as the bot in Element): new keys
      are uploaded, previous verifications are reset. Set it back to `false` afterwards.

### Messages, reactions, media
- [ ] Notices and messages with formatting (markdown via commonmark) render correctly
- [ ] Links in messages sent with `link_previews=False` (e.g. xkcd notifications) don't show previews in clients
      that support MSC4095
- [ ] Images (`!c xkcd` without `url_only`) display in encrypted and unencrypted rooms, with a BlurHash placeholder
      while loading
- [ ] Rate limiting: a command producing many messages quickly (e.g. `!c quote_links` with many quotes, or a script
      sending 20 `!c echo` commands) doesn't lose messages; any server-side rate limit is logged as `Ratelimit hit ...`
      and retried

### Room upgrades
- [ ] Upgrade the `upgrade` room (`/upgraderoom 12` in Element, with the option to invite its members, as the
      replacement of an invite-only room is invite-only too; without the invite the bot logs
      `Could not join ..., the replacement of ...` and retries every 5 minutes): the bot joins the replacement room,
      room-specific settings and plugin data (`dates`, `cashup`, `translate`, enabled
      `songlinks`/`youtube`/`friendly_frontends`) are moved, and commands work there (*scripted* for `dates`)
- [ ] With `leave_old_room: true` the bot leaves the old room after the move
- [ ] With `follow: false` the bot doesn't join the replacement (an invite by a non-botmaster is rejected)
- [ ] Upgrade bob-room (created on hs2, upgraded by bob): the bot follows across servers
- [ ] *(scripted)* Room version 12: the creator (alice, who isn't listed in the power levels) can run commands with a power level
      requirement (e.g. `!c date_del x`)
- [ ] `!c room_migrate <old> <new>` in the admin room moves settings between unrelated rooms and posts the result to
      the new room

### Resilience
- [ ] Stop hs1 while the bot runs: the bot logs `Unable to connect to homeserver, retrying in 15s...` and reconnects
      after hs1 is restarted, without manual intervention
- [ ] Stop hs2: the bot keeps working in rooms on hs1, messages from bob arrive once hs2 is back
- [ ] Timers keep running after a reconnect

## Plugins

Unless stated otherwise, run in main.

### cashup
- [ ] *(scripted)* `!c cashup-register alice; bob;` registers two users
- [ ] *(scripted)* `!c cashup-ae alice 10€` and `!c cashup-add-expense bob 4` record expenses; as alice, `!c cashup-ae 2`
      records for the sender's display name
- [ ] *(scripted)* `!c cashup-p` shows the state, `!c cashup` settles evenly (bob pays alice 4)
- [ ] `!c cashup-register alice 0.2; bob 0.8;` with expenses settles by percentage
- [ ] Data is room-specific and survives a restart and a room upgrade

### coingecko
- [ ] *(scripted: `cgprice bitcoin`)* `!c cgprice bitcoin`, `!c cgprice bitcoin usd`, `!c cgdetails ethereum` return data
- [ ] An unknown coin gives an error message, not an exception

### dates
- [ ] *(scripted)* `!c date_add test "in 2 minutes" Testdate` stores a date; a reminder is posted at the time of the event
- [ ] *(scripted, except `date`)* `!c date_add new_year "2030-01-01 00:00" "A new year"`, `!c date_list`,
      `!c date_next`, `!c date_show new_year`, `!c date new_year`
- [ ] Birthday of a room member (`!c date_add alice "01.01.1990"`) links the user
- [ ] `!c date_del test` needs PL 50, confirms with a ✅ reaction (❌ if there's no such date); `date_add` confirms
      with a message and ✅
- [ ] *(scripted, except the restart)* Dates are room-specific (not shown in plain), survive a restart and move with
      a room upgrade
- [ ] The daily timer posts reminders at the start of the day (set the system date or wait for midnight, optional)

### echo
- [ ] *(scripted)* `!c echo hello world` replies `hello world`

### federation_status
- [ ] *(scripted)* `!c federation` lists the servers in the room with their ports (`localhost:8481`, `localhost:8482`); servers
      not checked yet (joined since the last update) are listed as `not checked yet`
- [ ] `!c federation global` lists all servers known to the bot
- [ ] `!c federation_update` updates the data without errors
- [ ] With `report_connectivity_changes: true`, stopping hs2 posts an alert, restarting it posts a recovery message
      (requires a federation tester able to reach the local servers. The public one can't, so errors about it are
      expected and must not crash the plugin)

### friendly_frontends
- [ ] `!c friendly_frontends` (PL 50) enables it; carol (PL 0) is refused
- [ ] Links to X, YouTube, Instagram, Reddit, Medium, Imgur get the frontend link; tracking parameters are removed
- [ ] Facebook/LinkedIn/TikTok links (disabled by default) get no reply
- [ ] A frontend overridden in `friendly_frontends.yaml` is used; `""` disables the service
- [ ] `!c friendly_frontends` again disables it; the setting survives a restart and a room upgrade

### gamedetails
(needs PCGamingWiki credentials)
- [ ] `!c gd Portal 2` posts release dates, Steam price and reviews, ProtonDB tier, HowLongToBeat and pet-the-dog info
- [ ] A misspelled title lists the closest page names
- [ ] First `gd` after a cold start crawls the curator list (INFO lines with progress), later ones use the cache;
      after a restart within 24h no crawl starts
- [ ] With IsThereAnyDeal enabled, GOG price, best deal and all-time low are shown; without, `n/a` where expected

### help
- [ ] *(scripted)* `!c help` lists all plugins valid for the room; `manage_bot` only shows up in the admin room
- [ ] `!c help echo` lists echo's commands; `doc_url` from a plugin's yaml shows up

### manage_bot
In the admin room (`bot_rooms_cleanup` and `bot_leave_room` report rooms they couldn't leave):
- [ ] `!c bot_rooms_list` lists all rooms with name, id and member count
- [ ] `!c bot_leave_room <id>` makes the bot leave that room
- [ ] `!c bot_rooms_cleanup` leaves rooms where the bot is the only member (create one and have alice leave first)
- [ ] `!c room_migrate <old> <new>` (see [Room upgrades](#room-upgrades))
- [ ] Commands are ignored in other rooms and refused below `manage_bot_power_level`

### meter
- [ ] *(scripted)* `!c meter alice coolness` gives a randomized meter
- [ ] `special_items` from `meter.yaml` are respected

### oracle
- [ ] *(scripted)* `!c oracle Wird es morgen regnen?` gives a prediction

### pick
- [ ] *(scripted)* `!c pick python, java` → `Result: ...`
- [ ] *(scripted)* `!c pick python, java: is the better language` and `!c pick , not: python is %s useful` (an empty item gives
      `python is useful`, not `python is **** useful`)

### quote
- [ ] *(scripted: irc-style)* `!c quote_add <alice> hello | <bob> hi` (irc-style) and a multi-line matrix-style quote are stored
- [ ] `!c quote`, `!c quote 1`, `!c quote hello`, `!c quote hello 2`, `!c quote_stats`
- [ ] Reactions to a posted quote are counted and shown when the quote is posted again
- [ ] `!c quote_del 1` / `!c quote_restore 1` (PL 50, *scripted*: refused for carol)
- [ ] `!c quote_replace`, `!c quote_replace_nick`, `!c quote_del_annotations`, `!c quote_links`,
      `!c quote_links_fuzzy` (PL 100 where required) only in `manage_quote_rooms`
- [ ] Nicks of room members are linked as user pills

### roll
- [ ] *(scripted)* `!c roll 1d6`, `!c roll 3d8`; invalid input like `!c roll abc` gives a usage message

### sonarr
(needs a reachable Sonarr instance)
- [ ] `!c series` lists tracked series, `!c episodes` recreates the weekly posting
- [ ] The 5-minute timer edits the weekly posting with the current status
- [ ] Commands are only accepted in the configured `room_id`

### songlinks
(needs a musiclink.one API key)
- [ ] `!c songlinks` (PL 50) enables it; a Spotify/YouTube Music/Deezer link gets a songlink reply
- [ ] Disabling works; the setting survives a restart and a room upgrade

### spruch
- [ ] *(scripted)* `!c spruch` posts a random quote

### translate
- [ ] `!c translate` (PL `min_power_level`) enables translation with defaults; a German message is translated to
      English; `!c translate` again disables it
- [ ] `!c translate bi de en` translates both ways, `!c translate de en ja` one way
- [ ] The setting survives a restart and a room upgrade
- [ ] If Google Translate fails (freetranslate breaks occasionally), it's logged and the bot keeps running

### wiki
- [ ] *(scripted: `wiki`, `wd`)* `!c wiki Matrix`, `!c wiki de Matrix`, `!c w Python`, `!c wd Python` return summaries with links
- [ ] Ambiguous and non-existing keywords give a sensible reply

### wissen
- [ ] *(scripted)* `!c wissen` posts a random entry, `!c wissen 1` a specific one, an index out of range gives a message

### xkcd_comic
- [ ] *(scripted)* `!c xkcd` posts the latest comic as image, `!c xkcd 353` a specific one
- [ ] With `url_only: true` the url is posted instead
- [ ] The hourly timer posts a notification about a new comic in `room_list` (lower `known_recent` in
      `plugins/xkcd_comic/xkcd_comic.json` while the bot is stopped to force it); reacting to the notification posts the comic

### youtube
(needs a YouTube API key)
- [ ] `!c youtube` enables it; a YouTube link gets title, description, thumbnail and details
- [ ] With `enable_dislikes`, dislikes and sample size are shown
- [ ] Disabling works; the setting survives a restart and a room upgrade

## Before tagging the release

- [ ] All tests above passed, or their failures are understood and noted in the release notes
- [ ] The plugin data of the test environment, created with the previous release, still loads with the new one (keep
      a copy of `~/nio-smith-test/plugins/*/*.json` and `store/` from the previous release's tests)
- [ ] `docs/BREAKING.md` and the README are up to date
