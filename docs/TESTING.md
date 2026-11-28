Testing
===

Tests of the bot's basic functionality and of the included plugins, run by
[`tests/release_tests.py`](../tests/release_tests.py) against two local Synapse instances set up by
[`tests/testenv.py`](../tests/testenv.py). Run them before every release.

**Keep this file up to date**: when functionality is added or changed, add or adjust the matching checks in
`tests/release_tests.py` and their description in [Tests](#tests) in the same commit.

## Test environment

Two homeservers are needed. Several features only show up across servers: federation, invites from other servers
where the room summary isn't available, and room upgrades of rooms created on another server.

| Homeserver | Server name      | Client API (HTTP)       | Federation (TLS)  | Accounts                                   |
|------------|------------------|-------------------------|-------------------|--------------------------------------------|
| hs1        | `localhost:8481` | `http://localhost:8081` | `localhost:8481`  | `@bot`, `@alice` (botmaster), `@carol`     |
| hs2        | `localhost:8482` | `http://localhost:8082` | `localhost:8482`  | `@bob`                                     |

Everything lives outside the repository, in `~/nio-smith-test/` (adjust as needed).

### Setup with `tests/testenv.py`

`tests/testenv.py` does everything described in the following sections: it installs a pinned Synapse version, configures both homeservers, registers the accounts, configures the bot and copies the
plugins. Run it with the bot's virtualenv, from the repository:

```shell
.venv/bin/python tests/testenv.py setup     # once, or again to complete or update the environment
.venv/bin/python tests/testenv.py start     # copies the current plugins, starts both homeservers and the bot
.venv/bin/python tests/testenv.py command   # prints the command running the scripted tests against it
.venv/bin/python tests/testenv.py stop
```

It runs on Linux and macOS. `setup` and `start` first check what's needed (Python 3.13 or later, matrix-nio with
encryption, `openssl`, `localhost` resolving to `127.0.0.1`, the IPv6 loopback `::1`, free ports) and list everything missing before
changing anything. If no prebuilt Synapse package is available for the system, pip builds it from source, which needs
a Rust toolchain.

`setup` keeps existing accounts, rooms, plugin data and sessions, and can be run on an environment set up manually.
`--dir` and the port options (`--help`) allow several environments side by side, e.g. to try a setup from scratch
without touching the usual one. The Synapse version is pinned (`SYNAPSE_VERSION` in the script, or
`--synapse-version`), as newer ones may change defaults the tests rely on: raise it after checking.

When changing the setup, change both the script and the description below.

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

The plugins' sample configurations are used as they are. Plugins needing API keys, accounts or room ids
(`gamedetails`, `manage_bot`, `sonarr`, `songlinks`, `youtube`) aren't loaded then, which the tests don't need.

Start the bot from the repository with the test configuration and plugins:

```shell
cd ~/nio-smith-test
~/PycharmProjects/nio-smith/.venv/bin/python ~/PycharmProjects/nio-smith/main.py config.yaml plugins
```

The bot's working directory must be `~/nio-smith-test`, as `bot.db` and `store/` are relative to it.

## Tests

With the servers and the bot running, `tests/testenv.py command` prints the command running the tests with the
environment's ports. With the defaults:

```shell
cd ~/nio-smith-test
~/PycharmProjects/nio-smith/.venv/bin/python ~/PycharmProjects/nio-smith/tests/release_tests.py
```

The script logs in alice, carol and bob as encrypted clients (their stores and sessions are kept in `clients/`, so
that repeated runs don't hit the homeserver's rate limit for logins), creates new rooms on each run and checks the
bot's answers. It takes about 5 minutes, as some checks wait for timers (deferred invite rejection, date reminders),
and exits with 1 if a check failed. Options (`--help`) allow other server names, ports and command prefixes.

The script matches replies by time, as the bot doesn't mark its answers as replies: a timer posting in the same room
at the same moment can make a check fail. Run the tests again before treating such a failure as a bug.

### Rooms

Each run creates these rooms. Synapse creates rooms of version 12 by default: alice, as the creator, has an infinite
power level and isn't listed in the power levels.

| Room          | Created by | Members                | Encrypted | Version | Used for                                 |
|---------------|------------|------------------------|-----------|---------|------------------------------------------|
| main          | alice      | alice, bob, carol, bot | yes       | 12      | most commands, bob has power level 50    |
| plain         | alice      | alice, bot             | no        | 12      | unencrypted messages, room-specific data |
| reminders     | alice      | alice, bot             | yes       | 12      | the date reminder                        |
| upgrade       | alice      | alice, bob, bot        | yes       | 11      | the room upgrade to version 12           |
| carol group   | carol      | carol (bot invited)    | yes       | 12      | unauthorised invite                      |
| direct chats  | carol, bob | creator, bot           | yes       | 12      | direct chats, also from the other server |
| "direct chat" | carol      | carol (bot and alice invited) | yes | 12   | direct chat with several invitees        |

Commands below use the default prefix `!c`.

### Invites
- alice (botmaster) invites the bot to main: the bot joins
- carol (not a botmaster) invites the bot to a group room: it's rejected without joining. With
  `room_upgrades.follow: true` the rejection is deferred by 60s (the room might turn out to be the replacement of an
  upgraded room) and done with the next sync, so it takes 60-90s
- carol starts a direct chat with the bot: the bot joins
- bob (other server, not a botmaster) starts a direct chat with the bot: the bot joins
- carol starts a "direct chat" with the bot and alice at once: the bot doesn't stay
- The bot's joins may hit the homeserver's rate limit (Synapse: 10 in a row, then one every 10s), usually from the
  second run in a row on: the bot logs `Ratelimit hit trying to join ...` and joins after waiting, the checks allow
  for this

### Commands
- `!c echo ...` is answered in main by alice and by bob (other server), in plain (unencrypted), and in the direct
  chats of carol and bob
- Fuzzy matching: `!c ehco fuzzy` runs `echo`
- Several commands in one message, separated by an empty line, are all run
- An unknown command (`!c doesnotexist`) and an edit of a command (`* !c echo edit`) get no answer
- Power levels: carol (power level 0) gets `Required power level for command date_del x not met`, bob (50, other
  server) gets the ❌ reaction of `date_del` (no such date)
- All messages the bot sent during the run could be decrypted by the test users

### Room upgrade
- alice upgrades the `upgrade` room from version 11 to 12 and invites its members to the replacement, like Element
  offers to (the replacement of an invite-only room is invite-only too)
- The bot joins the replacement room and posts the settings it moved (`This room replaces ...`)
- A date added before the upgrade is listed in the replacement room
- alice, as the creator of the version 12 replacement, can run `date_del` (power level 50) without being listed in
  the power levels: ✅ reaction

### Plugins
- `help` lists the plugins (`echo`, `quote`, ...), `help echo` the commands of `echo`
- `pick`:
  - `pick python, java` picks one of them
  - `pick python, java: is the better language` gives `**<pick>** is the better language`
  - `pick , not: python is %s useful` gives `python is **not** useful` or `python is useful`, never
    `python is **** useful` (repeated until the empty item has been picked, at most 15 times)
- `roll 3d8` gives the result and the three dice, `roll abc` a usage message (`Malformed argument`)
- `meter alice coolness`, `oracle ...` and `spruch` give an answer, `wissen` a random and `wissen 1` the first entry
- `cashup`:
  - `cashup-register alice; bob;` registers the group
  - `cashup-ae alice 10€`, `cashup-add-expense bob 4` and, as alice, `cashup-ae 2` record the expenses
  - `cashup-p` shows the state, `cashup` settles evenly (bob owes alice 4.00€)
- `dates`:
  - `date_add new_year "2030-01-01 00:00" "A new year"` confirms with a message and ✅
  - `date_list`, `date_show new_year` and `date_next` show it, `date_list` in plain doesn't (room-specific)
  - `date_add soon "in 1 minute" Reminder test` in reminders: the reminder is posted at the time of the event
- `quote`:
  - `quote_add <alice> hello there <time> | <bob> hi` adds a quote (irc-style), `quote <time>` finds it
  - `quote_stats` shows the statistics
  - `quote_del 1` is refused for carol (power level 0)
- `federation` lists both servers with their ports (`localhost:8481`, `localhost:8482`). The public federation
  tester can't reach them, so they're listed as offline.
- `wiki Matrix` and `wd Python` answer with summaries from en.wikipedia.org and de.wikipedia.org
- `cgprice bitcoin` gives the price in EUR
- `xkcd 353` posts the comic as image in plain; in main, the image or the comic's caption is accepted
