Testing
===

[`tests/release_tests.py`](../tests/release_tests.py) tests the bot and the included plugins against two local Synapse
instances, set up by [`tests/testenv.py`](../tests/testenv.py). Run it before every release.

This file lists every check of the script: the command a test user sends, the lines the bot logs and what the other
users see. A run is verified against it: each `PASS`/`FAIL` line of the script carries the name of a check below, and the
bot's log and the messages it sent have to match.

**Keep this file up to date**: when functionality is added or changed, add or adjust the matching checks in
`tests/release_tests.py` and their description in [Checks](#checks) in the same commit.

## Test environment

Two homeservers are needed. Several features only show up across servers: federation, invites from other servers
where the room summary isn't available, and room upgrades of rooms created on another server.

| Homeserver | Server name      | Client API (HTTP)       | Federation (TLS)  | Accounts                                   |
|------------|------------------|-------------------------|-------------------|--------------------------------------------|
| hs1        | `localhost:8481` | `http://localhost:8081` | `localhost:8481`  | `@bot`, `@alice` (botmaster), `@carol`, `@loginbot` |
| hs2        | `localhost:8482` | `http://localhost:8082` | `localhost:8482`  | `@bob`                                     |
| hs3        | `localhost:8483` | `http://localhost:8083` | `localhost:8483`  | `@bot`, `@browserbot`, `@zaphod` (in MAS)     |

hs3 is the OAuth 2.0 part of the environment: it delegates its accounts to the
[Matrix Authentication Service](https://github.com/element-hq/matrix-authentication-service) (MAS, `http://localhost:8493`),
which keeps them in a PostgreSQL cluster of the environment's own (port `8494`, only on a Unix socket in the environment).
Two bot instances log in to it, `~/nio-smith-test/oauth-bot/` with a device code (`matrix.login: device_code`, MSC4341) and
`~/nio-smith-test/browser-bot/` with a browser (`matrix.login: browser`, MSC2964), for the [checks of the
logins](#logins). The part needs Linux, as MAS is only released
for it, and PostgreSQL's server programs (`initdb`, `pg_ctl`, `psql`, `createdb`; on Debian and Ubuntu the package
`postgresql`, whose own service isn't needed and can be disabled). Without them, `testenv.py setup` leaves it out and
the script skips these checks. Another instance, `~/nio-smith-test/password-bot/`, logs in to hs1 as `@loginbot`. The script
creates its account, and those of `@browserbot` and `@zaphod`, whose passwords are their names.

Everything lives outside the repository, in `~/nio-smith-test/` (adjust as needed).

### Setup with `tests/testenv.py`

`tests/testenv.py` does everything described in the following sections: it installs a pinned Synapse version, configures
both homeservers, registers the accounts, builds the Rust module, configures the bot and copies the plugins. Run it with
the bot's virtualenv, from the repository:

```shell
.venv/bin/python tests/testenv.py setup     # once, or again to complete or update the environment
.venv/bin/python tests/testenv.py start     # copies the current plugins, starts both homeservers and the bot
.venv/bin/python tests/testenv.py command   # prints the command running the scripted tests against it
.venv/bin/python tests/testenv.py stop
```

The tests run with the bot's key backup on, and once more with it off ([Key backup](#key-backup)):

```shell
.venv/bin/python tests/testenv.py start --key-backup off
```

If the bot is running, `start` restarts it when `--key-backup` changes the configuration; otherwise it leaves the
running bot as it is.

It runs on Linux and macOS. `setup` and `start` first check what's needed and list everything missing before changing
anything: Python 3.13 or later, matrix-nio with encryption for the test users' clients (`tests/requirements.txt`,
`pip install -r tests/requirements.txt`, which the bot itself doesn't need since 1.0.0), a Rust toolchain ([rustup](https://rustup.rs)) and maturin
(`pip install maturin`) for the Rust module, rapidfuzz (optional for the bot, but the tests check fuzzy
matching), `openssl`, `localhost` resolving to `127.0.0.1`, the IPv6 loopback `::1` and free ports. The requirements of
all plugins are installed by `setup` into the virtualenv it's run with, if any are missing, `start` only checks them. If no prebuilt Synapse package is available for the system, pip builds it from
source, which needs a Rust toolchain.

With the OAuth 2.0 part, `setup` also downloads MAS (`MAS_VERSION` in the script, or `--mas-version`, its checksum
checked against the release's), creates its PostgreSQL cluster in `postgres/`, generates its configuration and hs3's,
and registers its account; `start` and `stop` start and stop PostgreSQL, MAS and hs3 with the other homeservers. The
bot instances of the [checks of the logins](#logins) are started and stopped by the script, not by `start`.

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
# one every ~5 minutes. Don't raise the limit for joins (rc_joins): the bot has to cope with it, and the tests should
# show it does.
rc_invites:
  per_room: {per_second: 10, burst_count: 1000}
  per_user: {per_second: 10, burst_count: 1000}
  per_issuer: {per_second: 10, burst_count: 1000}
# by default 10 messages at once, then one every 5 seconds, which would delay most checks by 5 seconds, the test users'
# commands as well as the bot's answers. The release tests give the bot a rate limit in one check.
rc_message: {per_second: 1000, burst_count: 1000}
# by default 5 logins in a row from an address, then one every ~5 minutes, and 3 per account: the tests log in the
# admin, the bot through the admin API, and the bot again after its store was lost, all from localhost. Failed logins
# keep their limit.
rc_login:
  address: {per_second: 10, burst_count: 1000}
  account: {per_second: 10, burst_count: 1000}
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
synapse-venv/bin/register_new_matrix_user -c hs1/homeserver.yaml -u admin -p admin --admin    http://localhost:8081
```

The admin gives the bot a rate limit for messages in
[one check](#bot-answers-all-commands-despite-the-rate-limit) of how the bot copes with it, and removes it again.

To reset, stop the servers and delete `hs1/` and `hs2/` (except `homeserver.yaml`, the signing key and the TLS files),
plus the bot's `store/`.

### OAuth 2.0 setup (hs3 with MAS)

PostgreSQL's server programs are in `/usr/lib/postgresql/<version>/bin/` on Debian and Ubuntu. A cluster of the
environment's own, listening only on a Unix socket in the environment:

```shell
cd ~/nio-smith-test
initdb -D postgres -U postgres --auth=trust --no-locale -E UTF8
mkdir -p postgres-socket
pg_ctl start -w -D postgres -o "-p 8494 -k $PWD/postgres-socket -c listen_addresses=''" -l postgres.log
createdb -h $PWD/postgres-socket -p 8494 -U postgres mas
```

MAS, the release for the machine (`x86_64` or `aarch64`), in `mas-<version>/`, and its configuration with generated
secrets and keys:

```shell
mkdir -p mas-1.31.1 && curl -L https://github.com/element-hq/matrix-authentication-service/releases/download/v1.31.1/mas-cli-x86_64-linux.tar.gz | tar xz -C mas-1.31.1
mas-1.31.1/mas-cli config generate > mas.yaml
```

In `mas.yaml`, replace `http`, `database` and `matrix`, keep `secrets` and `passwords`, and add the rest (`{share}` is
the absolute path of `mas-1.31.1/share`, `{secret}` the generated `matrix.secret`):

```yaml
http:
  listeners:
    - name: web
      resources: [{name: discovery}, {name: human}, {name: oauth}, {name: compat}, {name: graphql}, {name: health},
                  {name: assets, path: "{share}/assets"}]
      binds: [{host: localhost, port: 8493}]
  public_base: http://localhost:8493/
  issuer: http://localhost:8493/
database:
  uri: postgresql:///mas?host=/home/{user}/nio-smith-test/postgres-socket&port=8494&user=postgres
matrix:
  kind: synapse
  homeserver: localhost:8483
  secret: "{secret}"
  endpoint: http://localhost:8083/
templates:
  path: "{share}/templates"
  assets_manifest: "{share}/manifest.json"
  translations_path: "{share}/translations"
policy:
  wasm_module: "{share}/policy.wasm"
  # the bot registers itself as a client, with http://localhost URIs
  data: {client_registration: {allow_insecure_uris: true}}
# the script logs in to MAS's pages several times from localhost, to approve the bot's logins
rate_limiting:
  login:
    per_ip: {burst: 1000, per_second: 10}
    per_account: {burst: 1000, per_second: 10}
  device_code_link: {burst: 1000, per_second: 10}
# a minute instead of 5, so the checks see the bot refresh its access token
experimental:
  access_token_ttl: 60
```

hs3 is set up like hs1 and hs2 (`localhost:8483`, client API on `8083`), all three servers' `federation_domain_whitelist`
lists all three, and hs3's `homeserver.yaml` delegates its accounts to MAS, without `enable_registration`:

```yaml
public_baseurl: http://localhost:8083/
matrix_authentication_service:
  enabled: true
  endpoint: http://localhost:8493/
  secret: "{secret}"
```

Start MAS before hs3 (it applies its database migrations on start), and register the bot's account in MAS:

```shell
mas-1.31.1/mas-cli -c mas.yaml server
mas-1.31.1/mas-cli -c mas.yaml manage register-user --yes --ignore-password-complexity --password bot bot
```

The second bot instance runs in `oauth-bot/` with a copy of the bot's configuration, its `matrix` section replaced:

```yaml
matrix:
  user_id: '@bot:localhost:8483'
  login: device_code
  homeserver_url: http://localhost:8083
  device_name: nio-smith-oauth
  enable_encryption: true
  # the script starts it with a new store, its cross-signing keys of the previous run can't be read anymore
  replace_cross_signing_keys: true
  botmasters: ['@alice:localhost:8481']
plugins:
  allowlist: [echo]
storage:
  store_filepath: ./store
```

### Bot setup

The bot's virtualenv needs `requirements.txt` and the requirements of all plugins, so that the tests cover as many as
possible, and the Rust module `smith_matrix` built from the working tree, optimized as it's released:

```shell
cd ~/claude/nio-smith
.venv/bin/pip install -r requirements.txt
for f in plugins/*/requirements.txt; do .venv/bin/pip install -r $f; done
.venv/bin/pip install maturin
VIRTUAL_ENV=$PWD/.venv .venv/bin/python -m maturin develop --release --manifest-path rust/Cargo.toml
```

Run `maturin develop` again after every change in `rust/`: `testenv.py start` does so when a file in `rust/` is newer
than the installed module, or its version differs from the bot's.

The bot loads the plugins' code from the repository (`plugins/` next to `main.py`), and their configuration and data
from `plugins/<name>/` in its configuration and data folders, which default to its working directory: a copy of the
plugins directory, so that test data and configuration don't end up in the working tree:

```shell
cd ~/nio-smith-test
rsync -a --delete --exclude .git --include '*.sample.yaml' --exclude '*.json' --exclude '*.json.bak.*' --exclude '*.yaml' \
  ~/claude/nio-smith/plugins/ plugins/
for f in plugins/*/*.sample.yaml; do cp -n "$f" "${f%.sample.yaml}.yaml"; done
cp ~/claude/nio-smith/sample.config.yaml config.yaml
```

`.git` is excluded for plugins developed in their own repositories inside `plugins/`. Run the rsync again after every
code change: it keeps test data and configuration, but updates the code.

`config.yaml`:
- `matrix.user_id: "@bot:localhost:8481"`, `user_password: "bot"`, `homeserver_url: http://localhost:8081`
- `matrix.botmasters: ["@alice:localhost:8481"]`
- `logging.level: INFO`. Set it to `DEBUG` to verify a run against the `[DEBUG]` log lines below, e.g. after changes to
  core functionality
- `command_prefix: "!"`
- `storage.store_filepath: "./store"`
- `room_upgrades.leave_old_room: true`
- `plugins.allowlist`: the names of all plugins, those in `old-plugins/` included, as `sample`, which the tests use, is only
  loaded if it's listed
- `limits`: `commands_per_minute`, `direct_chats_per_user` and `invites_per_hour` are 0, as the tests send more than any
  user does. The limits are checked by the [unit tests](#unit-tests)
- `plugins.denylist: [translate]`: `translate`
  is denied for now, as Google Translate refuses the bot's requests (see its checks below)

The plugins' sample configurations are used as they are, except for:
- `plugins/dates/dates.yaml`: `reminder_time: "00:00"`, so that the reminders of dates added for today are posted right
  away, whenever the tests run, and `celebration_interval: 0`, so that birthday persons are celebrated with chat effects
  several times in a row, not once an hour.
- `plugins/manage_bot/manage_bot.yaml`: `manage_bot_rooms` lists the room admin, as the plugin isn't loaded without a room.
  It's the only room which isn't created by each run: `testenv.py start` creates it once per environment as alice, inviting
  the bot and carol, and keeps its id in `admin_room`. The commands need power level 100 there (the default
  `manage_bot_power_level`), which alice has as its creator.
- `plugins/meter/meter.yaml`: `special_items: [["it", "wimdy"], ["alice", "wimdy"]]`, so that `meter alice wimdy`
  always reaches level 11.
- `plugins/quote/quote.yaml`: `legacy_room: "!legacy-quotes:localhost"`, a room which doesn't exist, which the quotes
  without a room planted by `testenv.py start` are moved to (see [Bot start](#bot-start)).
- `plugins/rss/rss.yaml`: `check_interval: 1`, so that new items are posted within a minute, and
  `allow_private_addresses: true`, as the script serves the feed on `127.0.0.1`.
- `plugins/projects/projects.yaml`: `check_interval: 1`, so that issues are pulled within a minute, and `allow_private_addresses: true`, as the script
  serves a Forgejo API on `127.0.0.1`.
- `plugins/uptimerobot/uptimerobot.yaml`: `base_url: http://127.0.0.1:8490`, where the script serves the API of
  UptimeRobot's status pages (`--uptimerobot-port`, the port has to be free while the tests run), and
  `check_interval: 0.5`, the shortest interval the plugin allows, so that outages and recoveries are posted within 30
  seconds.
- `plugins/federation_status/federation_status.yaml`: `verify_certificates: false`, as the homeservers' certificates
  are self-signed, `allow_private_addresses: true`, as they run on localhost, and `federation_tester_url: http://127.0.0.1:8492`, where the script serves the API of the
  federation tester (`--federation-tester-port`, the port has to be free while the tests run), as the public one can't
  reach the test servers.
- `plugins/friendly_frontends/friendly_frontends.yaml`: the script serves the frontends (`--frontends-port`, the port
  has to be free while the tests run):
  ```yaml
  frontends:
    twitter:
      frontend: ["http://127.0.0.1:8491/fast", "http://127.0.0.1:8491/slow", "http://127.0.0.1:8491/hanging"]
    reddit:
      frontend: ["http://127.0.0.1:8491/down", "http://127.0.0.1:8491/offline", "http://127.0.0.1:8491/blocked"]
    youtube:
      frontend: ["http://127.0.0.1:8491/error", "http://127.0.0.1:8491/missing"]
    instagram:
      frontend: ["http://127.0.0.1:8491/tarpit", "http://127.0.0.1:8491/botcheck"]
      marker: "Kittygram"
  ```
- `plugins/gamedetails/gamedetails.yaml` (`pcgw_username`, `pcgw_password`), `plugins/songlinks/songlinks.yaml`
  (`api_key`) and `plugins/youtube/youtube.yaml` (`api_key`): `release-tests`, a dummy, as the plugins aren't loaded
  without. The tests only check what works without an account. `testenv.py` keeps real credentials entered there, and
  renames songlinks' earlier item `API-key` to `api_key`.

Start the bot from the repository with the test configuration and plugins. `SSL_CERT_FILE` points `aiohttp`, which
e.g. `rss` uses, to certifi's CA certificates: Python's installers for macOS don't set up the system's.

```shell
cd ~/nio-smith-test
SSL_CERT_FILE=$(~/claude/nio-smith/.venv/bin/python -m certifi) \
  ~/claude/nio-smith/.venv/bin/python ~/claude/nio-smith/main.py config.yaml --plugin-dir old-plugins
```

The bot's working directory must be `~/nio-smith-test`, as `store/` is relative to it. `old-plugins/` is a further plugin
folder holding `nostromo/nostromo.py`, a plugin calling `sys.exit()` and scheduling a call after the year 9999, and
two plugins written for what 1.0.0 removed, which the bot skips (see [Bot start](#bot-start)), written by
`testenv.py start` each time: `delorean/delorean.py` imports `Plugin` from `core.plugin` (the old plugin interface),
`wopr/wopr.py` declares a `smith_api` plugin but imports `AsyncClient` from matrix-nio. `testenv.py start`
writes its output to `~/nio-smith-test/bot.out`.

With `NIO_SMITH_TEST_BOT` set for `testenv.py` and `release_tests.py`, another command runs the bot, e.g.
`/usr/bin/nio-smith` with the Debian package installed, which uses Debian's older Python packages. The Rust module
isn't built then. [`tests/package_tests.py`](#packages-and-arm64) does this for the packages of a release.

The Nix flake has a test of its own, `packaging/nix/test.nix`: a NixOS virtual machine with Synapse and the bot, run by the
module, which joins a room and answers. `nix flake check` runs it, faster with KVM. Nix only sees files known to git:
`git add` new ones before. If the release tests are run with the flake's package, `help` fails, as the package always
names its commit, also for a release.

## Running the tests

With the servers and the bot running, `tests/testenv.py command` prints the command running the tests with the
environment's ports. With the defaults:

```shell
cd ~/nio-smith-test
~/claude/nio-smith/.venv/bin/python ~/claude/nio-smith/tests/release_tests.py
```

The script logs in alice, carol and bob as encrypted clients (their stores and sessions are kept in `clients/`, so that
repeated runs don't hit the homeserver's rate limit for logins), and a second device of alice, `alice-unsigned`. alice,
bob and carol set up cross-signing with `tests/crosssigning.py` (the bot's own implementation on matrix-nio before
1.0.0), as the bot excludes
devices that aren't cross-signed by their owner. `alice-unsigned` doesn't, for the checks of this. Then the script
creates new rooms and runs the checks below in the order listed. The users send reactions encrypted in encrypted rooms,
as clients like Element do (matrix-nio sends them unencrypted), except for the check of unencrypted reactions. It
prints one line per check, `<mm:ss> PASS  <check>  (+<seconds>s)` or `<mm:ss> FAIL  <check>  (+<seconds>s)  [<what the bot sent>]`, with the time since
the start and since the previous check, then `<passed>/<total> passed in <m:ss>`, the checks that took longest (with the
work done before them) and the failed checks, and exits with 1 if a check failed. Most of a run's time is spent waiting
for timers and for the time checks of missing answers allow: 3s for an answer the bot would send right away, 6s over
the other server, longer for answers it would only send after fetching something. Options
(`--help`) allow other server names, ports and command prefixes.

After the timers' checks, the script runs the [checks of the logins](#logins), starting and stopping their bot instances
itself and approving the OAuth 2.0 logins as an admin would, over HTTP on MAS's pages. `--only logins` runs only these, in
about two minutes, without the bot of the environment. Without the OAuth 2.0 part, it prints `Skipping the checks of the OAuth 2.0 logins: the test environment has no OAuth 2.0
part (hs3 with MAS), see docs/TESTING.md` instead.

The script matches replies by time, as the bot doesn't mark its answers as replies: a reply arriving late, after the
next command, is counted for that one. A check of a reply waits until the reply matches, or its time is up, so messages
the bot posts in between, e.g. reminders, don't end it early. Run the tests again before treating a single failure as a
bug.

### Unit tests

`.venv/bin/python tests/unit_tests.py` checks parts of the core which don't need homeservers, mostly how they deal with
malicious input: text in messages, addresses and formats of images, large profiles of users and answers about rooms, the time limit for fetching them, images made to keep the bot busy or fill its memory, data of the old plugin interface, invites, limits, trust, logging in
again after the session ended (as long as the homeserver fails, a few times if it refuses the login), and
events matrix-rust-sdk can't handle, with the Rust module against a made-up homeserver (fields of the wrong type, numbers canonical JSON
doesn't have, deep nesting: the bot has to go on with its syncs and know who is in the room, also if version 1.0.0 stored such an event; verification requests it doesn't know must not hold up the syncs); that plugins calling `sys.exit()` while they're imported, configured or started don't end the bot; that calls with a next run after the year 9999, or due again and again, don't run in a loop; that plugins' data can't be nested so deep that it can't be read again, that half of a character in their data and state, or files in the locale's encoding, don't keep it from being saved or read, and which copies of it are kept; that the bot doesn't send its session to another homeserver
than the one it's from, and warns if the homeserver's address redirects to another one; and that plugins get their configuration with the replacements of upgraded rooms.
Plugins with tests of their own have them in `plugins/<plugin>/tests/`, run the same way.

`.venv/bin/python tests/tool_tests.py` checks that the release tools neither show their tokens nor send them to other servers, with
made-up tokens against local servers: `tools/release.py` and the script of `.forgejo/workflows/github-release.yml`. It publishes nothing. Run it after changing the tools and before every
release, with the folder of another checkout as argument for a branch without these tests.

All of them fail on [unexpected errors and warnings](#errors-and-warnings), also on Python's, e.g. about deprecated
functions or connections which aren't closed.

### Two environments at once

A second environment with other ports runs the tests at the same time, e.g. with and without key backup:

```
.venv/bin/python tests/testenv.py setup --dir ~/nio-smith-test2 --hs1-client-port 8181 --hs1-federation-port 8581 \
    --hs2-client-port 8182 --hs2-federation-port 8582 --hs3-client-port 8183 --hs3-federation-port 8583 --mas-port 8593 \
    --postgres-port 8594 --uptimerobot-port 8590 --frontends-port 8591 --federation-tester-port 8592 \
    --store-passphrase 'Shall we play a game?'
```

With `--store-passphrase`, the bot's store, session and recovery key are encrypted: a release is tested with and without.

`testenv.py command --dir` prints the command to run its tests.

### Packages and arm64

Before every release, all tests are run against the arm64 container image and the arm64 Debian package too, once
`tools/release.py image` and `deb` have built them, from the checkout they're built from:

```shell
.venv/bin/python tests/package_tests.py image
.venv/bin/python tests/package_tests.py deb
```

`tests/package_tests.py` unpacks the image, or Debian 13 with the package installed, into an environment of its own
(`~/nio-smith-test-image-arm64/`, `~/nio-smith-test-deb-arm64/`), sets it up with `testenv.py`, runs the tests and stops
it. Only the bot is emulated, by QEMU; the homeservers and the test users run natively, so a run takes about 13 minutes.
Both can run at the same time, as they use different ports. The result is [verified](#verifying-a-run) like any
other, the bot's log is `bot.out` in the environment.

It needs Linux with Podman, unprivileged user namespaces and QEMU registered with binfmt_misc (Debian and Ubuntu:
`qemu-user-binfmt`). `--arch amd64` tests the packages for amd64, `--use` other ones than those built, e.g. published
ones.

The image is looked up by its commit and architecture, not by its name: for a manifest list, Podman takes the image of
the machine's architecture despite `--platform`. For the same reason, give `--use` an image's ID, as printed by
`podman pull --platform linux/arm64`. An image of another architecture is refused.

### Key backup

A release is tested with two runs: the tests with the bot's key backup on, then `testenv.py start --key-backup off` and
the tests again, which turns the key backup off (`matrix.key_backup: false`). Then `testenv.py start --key-backup on`
again.

Before 1.0.0, the bot also ran on matrix-nio (`matrix.backend: nio`), and the tests moved it from matrix-nio to
matrix-rust-sdk (`--migrate`). The environment may still hold matrix-nio's store of those runs next to matrix-rust-sdk's
(`store/rust/`): the bot has moved from it, so the start-up check of 1.0.0 lets it start. The bot runs with
`matrix.backend: nio` in its configuration, which `testenv.py` sets, as a bot moved by v0.3 may still have it.

### Log lines of matrix-nio

Many lines below are still given as matrix-nio logged them before 1.0.0. The bot logs the lines of `core.nio_backend`,
`core.niosend`, `core.membership`, `core.devicetrust`, `core.verification`, `core.crosssigning` and `core.keybackup`,
modules removed in 1.0.0, as `core.rust_backend` instead, mostly with the same messages, except for:

| matrix-nio | matrix-rust-sdk (`core.rust_backend`) |
|------------|---------------------------------------|
| `Ratelimit hit trying to {action}, trying again in {n.n}s (Retry-After, retry: {n}/10).` | `... (homeserver, retry: {n}/10).`: the SDK reads `Retry-After` and `retry_after_ms` alike |
| `core.crosssigning [INFO] Signed the bot's device {device} with its self-signing key` | none, the SDK signs its device when uploading the keys |
| `core.crosssigning [INFO] Restored the bot's cross-signing keys from secret storage, the master key is {key}` | `Restored the bot's cross-signing keys from secret storage` |
| `core.keybackup [INFO] Set up secret storage ...`, `Stored the bot's cross-signing keys in secret storage ...`, `Created the key backup {version} ...` | none: the SDK sets up recovery as a whole after `Created the recovery key of @bot:localhost:8481 in {path}: with it, the bot's keys can be restored if its store is lost. ...` |
| nothing on later starts | `Backing up the bot's room keys to the existing key backup`, on every start with the key backup on |
| `core.devicetrust [INFO] Ignoring events in encrypted rooms like {room} from device {device} of {user}, as ...` | `Ignoring events in encrypted rooms like {room} from a device of {user}, as ...` |
| `core.niosend [WARNING] Not allowed to send m.room.message to {upgrade}: You don't have permission ...` | `Not allowed to send m.room.message to {upgrade}: Could not send m.room.message to {upgrade}: the server returned an error: [403 / M_FORBIDDEN] You don't have permission ...`, and the error in `core.roomupgrade`'s lines worded the same way |
| `core.nio_backend [ERROR] Error while connected to the homeserver, logging in again in 15s` | `Error while connected to the homeserver, trying again in 15s: {error}` |

On its first start, the bot logs `Logged in as a new device {device}` before `Logged in as @bot:localhost:8481`.
matrix-nio's own lines (`nio.*`) don't appear.

With `matrix.key_backup: false`, `bot's keys are in secret storage` isn't run, and `room keys in key backup` is replaced
by `room keys not in key backup when it's off`, so a run has one check less.

### Verifying a run

1. All checks print `PASS`, and the summary says `459/459 passed in <m:ss>`, with the key backup off one less
   (`458/458`). Without the OAuth 2.0 part, the 46 checks of the [device code login](#device-code-login) and the
   [browser login](#browser-login) are skipped: `413/413`, `412/412`.
2. The bot's log contains the lines listed with the checks, in that order. The script checks that there are no errors
   and warnings besides those it provokes, and prints the others (`unexpected: ...`), see
   [Errors and warnings](#errors-and-warnings), so nothing is left which is listed under
   [Log lines that mean a failure](#log-lines-that-mean-a-failure). Only the bot's own loggers matter, `core.*`, `plugins.*` and `__main__`:
   ```shell
   grep -E '^\S+ \S+ \| (core|plugins|__main__)[a-z_.]* \[' ~/nio-smith-test/bot.out
   ```
3. The messages listed with the checks are what alice, bob and carol see in their clients.

### Errors and warnings

A check of what a user sees passes even if the bot logs a problem along with it. So all errors, warnings and output
which isn't from the logger (tracebacks, warnings of Python) fail the tests, unless they're expected:

- `tests/release_tests.py` lists the lines its checks and the test environment provoke, and how often each may be logged:
  `EXPECTED_AT_START` and `EXPECTED_IN_TESTS` for the bot, `EXPECTED_IN_PASSWORD_LOGIN` and `EXPECTED_IN_OAUTH_LOGIN` for
  the bots of the [logins](#logins). Lines of libraries, e.g. matrix-rust-sdk, count too.
- The [unit tests](#unit-tests) and the plugins' tests list theirs in `EXPECTED`.

`tests/expected_log.py` compares them. A check provoking a new error or warning adds it to its list, as narrow as possible:
with the user, the reason and the number of times, so that the same line for another reason still fails.

### Notation

- Log lines are shown without the leading timestamp (`2026-11-29 12:09:18,158 | `): `<logger> [<LEVEL>] <message>`.
  `[DEBUG]` lines are only logged with `logging.level: DEBUG`.
- Placeholders are written in braces: `{main}` is the id of the room main (see [Rooms](#rooms)), `{n}` a number,
  `{time}` the time the run started (`HH:MM:SS`, part of the room names), `{...}` any text described next to it.
- Messages are given as their message type (`m.text` or `m.notice`) and their plain-text `body`, which is what the
  script checks. Bodies are Markdown, clients show the formatted version: `**x**` in bold, `` `x` `` as code. In
  multi-line bodies, lines ending in a Markdown line break end in two spaces, included in the blocks below. Edits are
  given and checked with their new content (`m.new_content`), which clients show instead of the fallback `* {body}`.
- A reaction is the bot reacting to the command's message, e.g. ✅ or ❌.
- *Check* is the condition the script tests, a regular expression searched in the bodies of the bot's events in reply
  (reactions as `<reaction ✅>`, images as `<image {body}>` or, uploaded encrypted, `<encrypted image {body}>`, events
  joined by ` ‖ `).

### Log lines allowed anywhere

In [`bot answers all commands despite the rate limit`](#bot-answers-all-commands-despite-the-rate-limit), the homeserver
rate-limits the bot's messages (10 in a row, then one a second), so the last answers are delayed. The bot sends one event after another and waits as
asked, as long as the `Retry-After` header says (MSC4041; Synapse rounds it up to whole seconds), shown in parentheses
(`retry_after_ms` or `default` would mean the header is missing):

```
core.membership [WARNING] Ratelimit hit trying to send m.room.message to {room}, trying again in {n.n}s (Retry-After, retry: {n}/10).
core.membership [WARNING] Ratelimit hit trying to send m.reaction to {room}, trying again in {n.n}s (Retry-After, retry: {n}/10).
```

Joins and leaves are rate-limited too, usually from the second run in a row on:

```
core.membership [WARNING] Ratelimit hit trying to join {room}, trying again in {n.n}s (Retry-After, retry: {n}/5).
core.membership [WARNING] Ratelimit hit trying to leave {room}, trying again in {n.n}s (Retry-After, retry: {n}/5).
```

With `logging.level: DEBUG`, every message and notice in the bot's rooms is logged as it arrives, including the bot's
own and edits. matrix-nio's lines about handling them (`nio.rooms [INFO] Room {room} handling event of type
RoomMessageText`) are dropped. Its lines about handling other events, e.g. `ReactionEvent`, and about the group
sessions of encrypted rooms (`Sharing group session for room {room}`, `Creating outbound group session for {room}`,
`Created outbound group session for {room}`, `Creating inbound group session for {room} from {key}`,
`Received new group session key for room {room} from {user}`, `Marking outbound group session for room {room} as shared`) are logged at `DEBUG` instead of `INFO`, so only with
`logging.level: DEBUG`:

```
core.nio_backend [DEBUG] Message in {room} ({room name}) from {sender}: {body}
core.nio_backend [DEBUG] Notice in {room} ({room name}) from {sender}: {body}
```

The projects plugin's timer pulls the repositories of the projects of earlier runs every minute, served by the script
on other ports then, and logs that it couldn't:

```
plugins.projects [INFO] couldn't pull the repository of project {n}: connection failed (ClientConnectorError)
```

### Log lines that mean a failure

- `core.niosend [WARNING] Could not send {type} to {room}, giving up: {error}. The event is lost!`: a
  message has been lost, e.g. rate-limited more than 10 times in a row
- `core.niosend [WARNING] Could not redact {event} in {room}: {error}`: the bot couldn't redact an event, e.g.
  remove the click on a button
- `core.niosend [WARNING] Not sending {type} to {room}: the event is too large ({n} bytes of content). The event is lost!`:
  a message has been rejected by the homeserver as larger than it accepts, a plugin has to send less
- `[ERROR]` and `[CRITICAL]` lines after `core.nio_backend [INFO] Logged in as @bot:localhost:8481`. An exception in a plugin is
  logged as `core.pluginloader [CRITICAL] Plugin failed to catch exception caused by {command}:` with its traceback
- `core.callbacks [ERROR] Error joining room {room}: {error}` and `core.membership [ERROR] Could not leave {room}: {error}`
- `core.nio_backend [ERROR] Error while connected to the homeserver, logging in again in 15s` with a traceback, and
  `core.nio_backend [WARNING] Unable to connect to homeserver, retrying in 15s...` while the homeservers are running: the bot
  lost its connection, if it logs in again repeatedly the homeserver blocks its logins (`Failed to login: Too Many Requests`)

## Bot start

`testenv.py start` waits for `core.nio_backend [INFO] Logged in as @bot:localhost:8481`. Before that the bot logs which plugins
it loaded. The tests need these lines:

```
core.pluginloader [INFO] Loaded plugin dates:
core.pluginloader [INFO]   Commands: date, dates, date_edit, date_del, date_add, date_list, date_next, date_show
core.pluginloader [INFO]   Hooks:    m.room.message
core.pluginloader [INFO]   Timers:   dates.day_start (daily at 00:00), dates.check_reminders (every 0:00:30)
core.pluginloader [INFO] Loaded plugin echo:
core.pluginloader [INFO]   Commands: echo
core.pluginloader [INFO] Loaded plugin federation_status:
core.pluginloader [INFO]   Commands: federation, federation_update
core.pluginloader [INFO]   Timers:   federation_status.check_federation (every 0:05:00)
core.pluginloader [INFO] Loaded plugin friendly_frontends:
core.pluginloader [INFO]   Commands: friendly_frontends
core.pluginloader [INFO]   Hooks:    m.room.message, m.replace
core.pluginloader [INFO] Loaded plugin gamedetails:
core.pluginloader [INFO]   Commands: gd, proton, deal
core.pluginloader [INFO] Loaded plugin help:
core.pluginloader [INFO]   Commands: help
core.pluginloader [INFO] Loaded plugin manage_bot:
core.pluginloader [INFO]   Commands: bot_rooms_list, bot_rooms_cleanup, bot_leave_room, room_migrate
core.pluginloader [INFO] Loaded plugin meter:
core.pluginloader [INFO]   Commands: meter
core.pluginloader [INFO] Loaded plugin oracle:
core.pluginloader [INFO]   Commands: oracle
core.pluginloader [INFO] Loaded plugin pick:
core.pluginloader [INFO]   Commands: pick
core.pluginloader [INFO] Loaded plugin projects:
core.pluginloader [INFO]   Commands: project, projects, ideas, idea, vote, done, drop, reopen, forget
core.pluginloader [INFO]   Hooks:    m.reaction
core.pluginloader [INFO]   Timers:   projects.pull_repositories (every 0:01:00)
core.pluginloader [INFO] Loaded plugin quote:
core.pluginloader [INFO]   Commands: quote, quote_add, quote_list, quote_search, quote_stats, quote_del, quote_restore, quote_replace, quote_undo, quote_replace_nick, quote_del_annotations, quote_share, quote_unshare, quote_links, quote_links_fuzzy
core.pluginloader [INFO]   Hooks:    m.reaction
core.pluginloader [INFO] Loaded plugin roll:
core.pluginloader [INFO]   Commands: roll
core.pluginloader [INFO] Loaded plugin rss:
core.pluginloader [INFO]   Commands: rss_add, rss_remove, rss_titles, rss_list, rss_check
core.pluginloader [INFO]   Timers:   rss.check_all_feeds (every 0:01:00)
core.pluginloader [INFO] Loaded plugin sample:
core.pluginloader [INFO]   Commands: sample, sample_store, sample_read, sample_clear, sample_link_user, sample_user, sample_profile, sample_room, sample_bot, sample_reaction_test, sample_react, sample_buttons, sample_watch_edits, sample_notices, sample_replace, sample_add_command, sample_schedule, sample_sleep, sample_expandable_message, sample_expandable_notice, sample_send_image, sample_fetch_image, sample_list_servers_on_room, sample_count_rooms_for_server, sample_link_users_per_server, sample_test_message_delay, sample_read_config, sample_markdown, sample_read_reply, sample_ref
core.pluginloader [INFO]   Timers:   sample.daily (daily at 04:00)
core.pluginloader [INFO] Loaded plugin songlinks:
core.pluginloader [INFO]   Commands: songlinks
core.pluginloader [INFO]   Hooks:    m.room.message, m.replace
core.pluginloader [INFO] Loaded plugin spruch:
core.pluginloader [INFO]   Commands: spruch
core.pluginloader [INFO] Loaded plugin translate:
core.pluginloader [INFO]   Commands: translate
core.pluginloader [INFO]   Hooks:    m.room.message
core.pluginloader [INFO] Loaded plugin uptimerobot:
core.pluginloader [INFO]   Commands: uptime, uptime_list, uptime_add, uptime_remove, uptime_downtime
core.pluginloader [INFO]   Timers:   uptimerobot.check_dashboards (every 0:00:30)
core.pluginloader [INFO] Loaded plugin wiki:
core.pluginloader [INFO]   Commands: w, wd, wiki
core.pluginloader [INFO] Loaded plugin wissen:
core.pluginloader [INFO]   Commands: wissen
core.pluginloader [INFO] Loaded plugin xkcd:
core.pluginloader [INFO]   Commands: xkcd, xkcd_auto
core.pluginloader [INFO]   Timers:   xkcd.xkcd_check (every 1:00:00)
core.pluginloader [INFO] Loaded plugin youtube:
core.pluginloader [INFO]   Commands: youtube
core.pluginloader [INFO]   Hooks:    m.room.message, m.replace
```

After the first sync, following `Logged in as`, the bot starts the plugins' timers (see
`core/scheduler.py`), which run from then on when they're due, instead of being checked with each sync:
`core.pluginloader [INFO] Starting the timers of the plugins`.

The two plugins in `old-plugins/` are skipped, logged among the `Loaded plugin` lines, where `{env}` is the test
environment's folder:

```
core.pluginloader [ERROR] Skipping plugin delorean in {env}/old-plugins: it imports core.plugin, it's written for the old plugin interface, which has been removed in 1.0.0. See "Moving from the old interface" in docs/PLUGINS.md to update it to smith_api.
core.pluginloader [ERROR] Skipping plugin wopr in {env}/old-plugins: it imports nio, it's written for matrix-nio, which the bot doesn't run on anymore. See "Moving from the old interface" in docs/PLUGINS.md to update it to smith_api.
```

matrix-nio is installed in the bot's virtualenv for the tests' clients: `wopr` is skipped all the same. Without these
lines, a plugin of the old interface would fail without its admin learning why, or one using matrix-nio would run with a
client of its own. The checks [plugin of the old interface skipped, plugin of matrix-nio skipped](#plugin-of-the-old-interface-skipped-plugin-of-matrix-nio-skipped)
look for them in `bot.out`.

A plugin whose requirements aren't installed would be skipped with
`core.pluginloader [WARNING] Skipping plugin {plugin}, module {module} is missing. Its requirements are listed in plugins/{plugin}/requirements.txt.`.

`testenv.py start` also adds three entries in the data format of the dates plugin before version 2 to its data
(`stored_dates` in `plugins/dates/dates.json`, jsonpickle objects of `plugins.dates.dates.StoreDate`), for the room
`!legacy:localhost`, which doesn't exist, replacing what has been converted from them at the previous start: the dates
`towel_day` (2030-05-25, without a time of day) and `elevenses` (2030-05-25 11:00), and the birthday of
`@marty:localhost`, and deletes the backups saved when converting them at earlier starts. The data is written as the old
plugin interface wrote it, without a version. When the plugin starts, it reads it as version 1 of its data, saves a
backup (`plugins/dates/dates.json.bak.v1.{YYYYmmdd-HHMMSS}`), converts them and logs
`plugins.dates [INFO] dates: migrated 3 of 3 dates and birthdays to the storage format of version 2`.
Without this line, or with fewer than 3 migrated, dates stored by earlier versions would be lost.

Likewise, `testenv.py start` adds three quotes in the data format of the quote plugin before version 3 to its data
(`quotes` in `plugins/quote/quote.json`, jsonpickle objects of `plugins.quote.quote.Quote`), replacing the quotes stored in
that format before and what has been converted from them at the previous start, and deletes the backups saved when
converting them at earlier starts:
- 900001 of the room `!quotes:localhost`, which doesn't exist, by Moss with an annotation and two 😂 reactions,
- 900002 by Marvin, without a room,
- 900003 added on irc in the format of version 1, as text without lines: `<@Arthur> Don't panic | * Ford grabs his towel`,
  without a room, with the channel `#hhgttg`, the user `zaphod` and the rank 5.

The data is written as the old plugin interface wrote it, without a version. When the plugin starts, it reads it as
version 1 of its data, saves a backup (`plugins/quote/quote.json.bak.v1.{YYYYmmdd-HHMMSS}`), converts the quotes and
logs:
```
plugins.quote [INFO] quote: migrated 3 quotes to the storage format of version 3, 2 without a room
plugins.quote [INFO] quote: moved 2 quotes without a room to the legacy_room !legacy-quotes:localhost
```
Without these lines, quotes stored by earlier versions would be lost. They keep their ids, so the quotes added by the tests
get ids from 900004 on.

`testenv.py start` also writes the state of the songlinks plugin as the old plugin interface did
(`plugins/songlinks/songlinks_state.json`, jsonpickle objects of `core.plugin.PluginHook`), with songlinks turned on in
the room `!songlinks:localhost`, which doesn't exist, as dynamic hooks of `songlinks_message` and `songlinks_edit`. When
the plugin starts, it adds the room to the rooms songlinks are turned on in, in its data (`rooms` in
`plugins/songlinks/songlinks.json`), and the bot logs:
```
core.smith_runtime [INFO] Plugin songlinks has taken over the dynamic registrations of the old plugin interface in plugins/songlinks/songlinks_state.json, it's kept as plugins/songlinks/songlinks_state.json.old.
```
Without this line, the rooms songlinks were turned on in would be lost when upgrading, or the old state would be
replaced without being taken over, if `core.smith_runtime [WARNING] plugins/songlinks/songlinks_state.json is the state of the old plugin interface, which plugin songlinks doesn't use anymore.` is logged instead.

Right before `Logged in as`, the bot repeats the warnings and errors of its own loggers (`core`, `plugins`, `smith_api`,
`__main__`) since it read its configuration, the first line of each, with repeated ones counted. With the lines above,
```
core.startuplog [ERROR] Started with 2 errors and 3 warnings, repeated here in case they've scrolled by:
core.startuplog [ERROR]   core.pluginloader [ERROR] Skipping plugin delorean in {env}/old-plugins: it imports core.plugin, it's written for the old plugin interface, which has been removed in 1.0.0. See "Moving from the old interface" in docs/PLUGINS.md to update it to smith_api.
core.startuplog [ERROR]   core.pluginloader [ERROR] Skipping plugin wopr in {env}/old-plugins: it imports nio, it's written for matrix-nio, which the bot doesn't run on anymore. See "Moving from the old interface" in docs/PLUGINS.md to update it to smith_api.
core.startuplog [WARNING]   core.smith_data [WARNING] Converted the data of plugin dates from version 1 to 2, the previous version is kept as plugins/dates/dates.json.bak.v1.{YYYYmmdd-HHMMSS}
core.startuplog [WARNING]   core.smith_data [WARNING] Converted the data of plugin quote from version 1 to 2, the previous version is kept as plugins/quote/quote.json.bak.v1.{YYYYmmdd-HHMMSS}
```
at most 20 of them, followed by `core.startuplog [ERROR]   ... and {n} more, see above` if there are more. It's logged
at the first login only, not when the bot logs in again later. Without these lines, warnings and errors logged while
the plugins are loaded would scroll by unnoticed.

## Rooms

Each run creates these rooms, named with the time the run started. Synapse creates rooms of version 12 by default:
alice, as the creator, has an infinite power level and isn't listed in the power levels.

| Room            | Name                 | Created by     | Invited         | Encrypted | Version | Used for                                    |
|-----------------|----------------------|----------------|-----------------|-----------|---------|---------------------------------------------|
| `{main}`        | `main {time}`        | alice          | bob, carol, bot | yes       | 12      | most commands; bob, bot: power level 50     |
| `{plain}`       | `plain {time}`       | alice          | bot             | no        | 12      | unencrypted messages, room-specific data    |
| `{reminders}`   | `reminders {time}`   | alice          | bot             | yes       | 12      | the date reminders                          |
| `{birthdays}`   | `birthdays {time}`   | alice          | carol, bot      | yes       | 12      | celebrating carol's birthday                |
| `{feeds}`       | `feeds {time}`       | alice          | bot             | yes       | 12      | the feed's new items                        |
| `{status}`      | `status {time}`      | alice          | bot             | yes       | 12      | the status pages' outages and recoveries    |
| `{previews}`    | `previews {time}`    | alice          | bot             | yes       | 12      | plugins reacting to messages                |
| `{upgrade}`     | `upgrade {time}`     | alice          | bob, bot        | yes       | 11      | the room upgrade to version 12              |
| `{group}`       | `carol group {time}` | carol          | bot             | yes       | 12      | unauthorised invite                         |
| `{dm_carol}`    | none, direct chat    | carol          | bot             | yes       | 12      | direct chat                                 |
| `{dm_bob}`      | none, direct chat    | bob            | bot             | yes       | 12      | direct chat from the other server           |
| `{dm_multi}`    | none, direct chat    | carol          | bot, alice      | yes       | 12      | "direct chat" with several invitees         |
| `{dm_unsigned}` | none, direct chat    | alice-unsigned | bot             | yes       | 12      | verification from a device not cross-signed |

bob and carol join the rooms they're invited to. Room ids of version 12 rooms have no server name
(`!ST8F91p_kD_RGs5jHVLCYgx6CyHFUP7kCVRjYQZT2S0`), those of version 11 have one (`!kocLTZPHogTKLsLryb:localhost:8481`).

The bot's log shows each invite as it arrives:

```
core.callbacks [INFO] Got invite to {room} from {inviter}.
```

## Checks

Commands use the default prefix `!`, directly followed by the command (`!help`). Each check is listed under the name
the script prints.

### Bot start

#### `bot's devices are cross-signed`

alice and bob query the bot's keys from their homeservers, as their clients would. Clients may exclude devices that
aren't cross-signed by their owner ([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)), not
showing their messages in encrypted rooms.

- Log, on the first start in a new environment, before `core.nio_backend [INFO] Logged in as @bot:localhost:8481`:
  ```
  core.crosssigning [INFO] Uploaded new cross-signing keys, the master key is {key}
  core.crosssigning [INFO] Signed the bot's device {device} with its self-signing key
  ```
  On later starts the bot logs nothing about its keys, as they're still valid.
- Check: for both users, the bot has a master key, which signs its self-signing key, and each of the bot's devices is
  signed by the self-signing key. A device left behind by an earlier session of the bot fails the check: log it out.

Replacing existing keys needs restarts and another client, so it isn't scripted. To check it manually, stop the bot,
log in as the bot with Element, let Element reset the account's cryptographic identity (it offers this instead of
verifying the new session), and start the bot again:
- With the Element session still logged in, the bot keeps Element's keys and refuses verification:
  ```
  core.crosssigning [ERROR] @bot:localhost:8481 already has cross-signing keys whose private keys the bot doesn't have, e.g. because it has been logged in with another client, and the account has other sessions: {device} ({name}). Users can't verify the bot, ...
  ```
  The check above fails then.
- After logging out the Element session and restarting the bot, it replaces the keys:
  ```
  core.crosssigning [WARNING] Replacing the cross-signing keys of @bot:localhost:8481, whose private keys the bot doesn't have, as the bot is its only session. Everyone who has verified @bot:localhost:8481 before has to verify it again.
  core.crosssigning [INFO] Uploaded new cross-signing keys, the master key is {key}
  core.crosssigning [INFO] Signed the bot's device {device} with its self-signing key
  ```
- With `replace_cross_signing_keys: true` and the Element session logged in, the keys are replaced too, after
  `core.crosssigning [WARNING] Replacing the cross-signing keys of @bot:localhost:8481, as replace_cross_signing_keys is set. ...`

Restoring the keys from secret storage needs restarts as well, so it isn't scripted either. To check it manually, stop
the bot, delete `store/cross_signing.json` and start the bot again. Then once more, with `store/cross_signing.json` and
`store/recovery_key` deleted, and the recovery key set as `matrix.recovery_key` (copy it before):
- Log, both times, before `core.nio_backend [INFO] Logged in as @bot:localhost:8481`:
  `core.crosssigning [INFO] Restored the bot's cross-signing keys from secret storage, the master key is {key}`, with
  the master key the bot had before, and nothing about replacing keys or the key backup.
- The check above passes, with the same master key as before. Afterwards, put back
  `store/recovery_key` and remove `matrix.recovery_key` again, as `bot's keys are in secret storage` reads the key from
  the store.

#### `bot's keys are in secret storage`

After setting up cross-signing, the bot backs up its keys (`core/keybackup.py`, `matrix.key_backup`, on by default): it
creates a recovery key, kept in `store/recovery_key`, secret storage in its account data and a key backup on hs1. The
script reads them as the bot, logged in through the admin API (the device Synapse creates for it is deleted afterwards,
as the bot replaces secret storage it can't read only if it's the account's only session), with the recovery key from
the bot's store (`--bot-store`, default `store`), as a client restoring the bot would.

- Log, on the first start in a new environment, before `core.nio_backend [INFO] Logged in as @bot:localhost:8481`:
  ```
  core.keybackup [WARNING] Created the recovery key of @bot:localhost:8481: {recovery key} - with it, the bot's keys can be restored from its key backup, keeping its identity and its encrypted history if its store is lost. ...
  core.keybackup [INFO] Set up secret storage for @bot:localhost:8481 with the key {key id}
  core.keybackup [INFO] Stored the bot's cross-signing keys in secret storage: master, self_signing, user_signing
  core.keybackup [INFO] Created the key backup {version} of @bot:localhost:8481, all room keys of the bot are uploaded to it
  ```
  On later starts the bot logs nothing about its backup, as it's still valid.
- Check: the recovery key matches the default secret storage key (`m.secret_storage.default_key`), which decrypts
  `m.cross_signing.master`, `.self_signing` and `.user_signing`, the master key being the one alice sees for the bot,
  and `m.megolm_backup.v1`, the private key of the current key backup, which is signed by the bot's master key.

Secret storage or a backup the bot can't read needs restarts and changes to the bot's account data, so it isn't scripted.
To check it manually, stop the bot and make another secret storage key the default, e.g. by letting Element set up
recovery as the bot, or by writing `m.secret_storage.key.{id}` and `m.secret_storage.default_key` with the admin API's
token of the bot, and start the bot again:
- With another session of the bot logged in, it doesn't back up its keys:
  ```
  core.keybackup [ERROR] Not backing up the bot's keys: @bot:localhost:8481 already has a secret storage the bot can't read, e.g. set up by another client, and the account has other sessions: {device} ({name}). ...
  ```
  The check above fails then.
- As the account's only session, or with `replace_cross_signing_keys: true`, it replaces them, keeping its recovery key:
  ```
  core.keybackup [WARNING] Replacing the secret storage of @bot:localhost:8481, which the bot can't read, as the bot is its only session.
  core.keybackup [INFO] Set up secret storage for @bot:localhost:8481 with the key {key id}
  core.keybackup [INFO] Stored the bot's cross-signing keys in secret storage: master, self_signing, user_signing
  core.keybackup [WARNING] Replacing the key backup {version} of @bot:localhost:8481, which the bot can't read, as the bot is its only session.
  core.keybackup [INFO] Created the key backup {version + 1} of @bot:localhost:8481, all room keys of the bot are uploaded to it
  ```
- With another recovery key set as `matrix.recovery_key`, it doesn't back up its keys:
  `core.keybackup [ERROR] Not backing up the bot's keys: matrix.recovery_key doesn't match the secret storage of @bot:localhost:8481.`

#### `matrix.backend` (manual)

Since 1.0.0, the bot always runs on matrix-rust-sdk. `nio` is ignored with a warning, see
[What 1.0.0 refuses](#what-100-refuses), as is `rust`. With another value, e.g. `matrix.backend: libolm`, it exits with
`core.errors.ConfigError: matrix.backend must be left out, the bot always runs on matrix-rust-sdk since 1.0.0, not libolm`.
- Without the module `smith_matrix` (`pip uninstall smith_matrix`), the bot exits before loading plugins with
  `__main__ [CRITICAL] The bot needs the module smith_matrix, which isn't installed: see "smith_matrix" in docs/SETUP.md.`
  Without this line, a bot on a platform without the prebuilt module would fail without saying what's missing.
- With a module of another version than the bot's, e.g. built before raising the version, it starts after
  `core.rust_backend [WARNING] The module smith_matrix has version {version}, the bot {version}: install the matching one with `pip install -r requirements.txt`, or build it from rust/ (see docs/SETUP.md)`.
  `testenv.py start` builds it again in that case, so try it by starting the bot by hand.

### Invites

#### `invite by botmaster: bot joins`

alice (botmaster) creates main and invites the bot. The bot also joins plain, reminders and upgrade, which aren't checked
separately.

- Log:
  ```
  core.callbacks [INFO] Got invite to {main} from @alice:localhost:8481.
  core.callbacks [INFO] Joined {main}
  ```
- Check: the bot's membership in main becomes `join` within 120s.

#### `direct chat by non-botmaster: bot joins`

carol (not a botmaster) creates a direct chat, inviting the bot only.

- Log:
  ```
  core.callbacks [INFO] Got invite to {dm_carol} from @carol:localhost:8481.
  core.callbacks [INFO] Joined {dm_carol}
  ```
- Check: the bot's membership becomes `join` within 120s.

#### `direct chat from other server: bot joins`

bob (hs2, not a botmaster) creates a direct chat, inviting the bot only.

- Log:
  ```
  core.callbacks [INFO] Got invite to {dm_bob} from @bob:localhost:8482.
  core.callbacks [INFO] Joined {dm_bob}
  ```
  If hs1 can't get the room summary from hs2, `core.callbacks [INFO] Could not get the summary of {dm_bob}, joining to verify that it is a direct chat.`
  comes before `Joined`.
- Check: the bot's membership becomes `join` within 120s.

#### `direct chat with several invitees: bot doesn't stay`

carol creates a direct chat inviting the bot and alice at once. The bot joins, sees three joined or invited members and
leaves, either at once or when checking again 10s later.

- Log:
  ```
  core.callbacks [INFO] Got invite to {dm_multi} from @carol:localhost:8481.
  core.callbacks [INFO] Joined {dm_multi}
  core.callbacks [WARNING] Leaving {dm_multi} due to unauthorised invite, it is not a direct chat (3 joined or invited members).
  ```
- Check: the bot's membership becomes `leave` within 120s.

#### `direct chat others are invited to later: bot leaves`

carol creates a direct chat inviting only the bot. 12 seconds after the bot has joined, when it has checked the members
twice, she invites bob.

- Check: the bot's membership becomes `leave` within 120s.

#### Events matrix-rust-sdk can't handle

`bot survives a deeply nested event`, `bot survives redacting a number with a fraction`, `bot survives invites with a
field of the wrong type`: any of these events would make each sync of the bot fail, if the vendored matrix-rust-sdk
didn't make them safe (`rust/vendor/README.md`). carol creates a direct chat of room version 5 with the bot, as newer
versions don't allow numbers with a fraction. She changes her own member event in it: with content nested 124 levels
deep, then with the number 1.5 instead, so that the server sends the nested content along as the previous one, and
redacts that event. Then she invites the bot to another room, twice within 3 seconds, with `is_direct` as a string.

- Log (the invites to the second room, 30 seconds later):
  ```
  core.roomupgrade [WARNING] Rejecting invite to {odd_invites} due to unauthorised invite.
  ```
- Check: after each step, the bot answers carol's `!echo` in the direct chat.

The rejection of the invite to carol's group room is checked [at the end](#invite-to-group-room-by-non-botmaster-rejected).

### Commands

Each command is logged when it's run:

```
core.pluginloader [DEBUG] Running Command {command line without the prefix} with args {arguments as a Python list}
```

| Check                                     | Sent by | Room       | Message                         | Log (`core.pluginloader [DEBUG]`)                          | Reply (`m.notice`) |
|-------------------------------------------|---------|------------|---------------------------------|------------------------------------------------------------|------------------|
| `echo in encrypted room`                  | alice   | main       | `!echo hello alice`             | `Running Command echo hello alice with args ['hello', 'alice']` | `hello alice` |
| `echo in encrypted room from other server`| bob     | main       | `!echo hello bob`               | `Running Command echo hello bob with args ['hello', 'bob']` | `hello bob`      |
| `echo in unencrypted room`                | alice   | plain      | `!echo plain`                   | `Running Command echo plain with args ['plain']`           | `plain`          |
| `echo in direct chat`                     | carol   | dm_carol   | `!echo dm`                      | `Running Command echo dm with args ['dm']`                 | `dm`             |
| `echo in direct chat from other server`   | bob     | dm_bob     | `!echo dm bob`                  | `Running Command echo dm bob with args ['dm', 'bob']`      | `dm bob`         |
| `fuzzy matching`                          | alice   | main       | `!ehco fuzzy`                   | `Running Command ehco fuzzy with args ['fuzzy']`           | `fuzzy`          |

Check: the reply's body contains the text. Replies over federation may take up to 25s.

#### `room keys in key backup`

The room key of alice's message `echo in encrypted room`, which the bot received with it.

- Check: within 20s, the bot's key backup holds the room key of the session alice sent the message with, in main,
  decrypted with the backup key from the bot's secret storage, its `sender_key` being alice's device's identity key.

#### `room keys not in key backup when it's off`

Instead of the check above, with `matrix.key_backup: false`. Run it on a store the bot has used with
the key backup on (`testenv.py start --key-backup off` after a run with it on): matrix-sdk resumes the backup of its
store by itself, only the module's setting keeps it from uploading (`rust/vendor/README.md`).

- Check: within 10s, the bot's key backup on the homeserver doesn't hold the room key.

#### `bot's messages unreadable on a device that isn't cross-signed`

The bot doesn't share the room key of main with `alice-unsigned`
([MSC4153](https://github.com/matrix-org/matrix-spec-proposals/pull/4153)), which receives the reply to
`echo in encrypted room`, too.

- Check: within 10s, `alice-unsigned` receives the reply, and can't decrypt it.

#### `bot's encrypted to-device messages contain its device keys`

The room key the bot sends to alice's device with `echo in encrypted room`
([MSC4147](https://github.com/matrix-org/matrix-spec-proposals/pull/4147)).

- Check: one of the bot's decrypted to-device payloads alice received contains `sender_device_keys`, the bot's device
  keys with at least two signatures: by the device and by its self-signing key.

#### `command from a device that isn't cross-signed ignored in encrypted room`

`alice-unsigned` in main: `!echo unsigned`

- Log, once per device and start of the bot:
  `core.devicetrust [INFO] Ignoring events in encrypted rooms like {main} from device {device} of @alice:localhost:8481, as it isn't cross-signed by its owner (MSC4153). ...`
- Check: no reply within 3s.

#### `unencrypted command in encrypted room ignored`

alice sends `!echo plaintext` unencrypted to main, through the API instead of nio's `room_send()`, which would encrypt
it. An unencrypted event doesn't tell which device sent it, so the bot ignores it like one from a device that isn't
cross-signed.

- Log, once per user and start of the bot:
  `core.devicetrust [INFO] Ignoring unencrypted events in encrypted rooms like {main} from @alice:localhost:8481, as their device can't be checked (MSC4153).`
- Check: no reply within 3s.

#### `command from a device that isn't cross-signed answered in unencrypted room`

`alice-unsigned` in plain: `!echo unsigned plain`

- Reply: `m.notice` `unsigned plain`
- Check: this reply

#### `verification from a device that isn't cross-signed: user told unencrypted`

`alice-unsigned` in dm_unsigned: a verification request (`m.key.verification.request` to the bot, emoji only), as
clients send it. As the device can't read the bot's encrypted answers, the bot warns and tells the user unencrypted.

- Log:
  ```
  core.verification [INFO] @alice:localhost:8481 requested verification in {dm_unsigned}
  core.verification [WARNING] The device {device} @alice:localhost:8481 requested verification with in {dm_unsigned} isn't cross-signed by them, ...
  ```
- Reply: an unencrypted `m.notice`
  `I can't answer your verification request: this session isn't verified with your other sessions, ...`, and the
  encrypted `m.key.verification.ready`, which `alice-unsigned` can't decrypt. The verification expires after 10 minutes.
- Check: the unencrypted notice

#### `bot answers at once despite verification requests`

alice sends 4 verification requests to all of the bot's devices and 4 in plain, from a device the bot doesn't know, `ZUUL`. Right
after them, carol in main: `!echo Who you gonna call`

- Log: 4 times `core.rust_backend [INFO] Refusing verification by @alice:localhost:8481 outside a direct chat`. Those in plain are
  only in the module's debug log.
- Reply: `m.notice` `Who you gonna call`
- Check: this reply within 5s

#### Emoji verification and changed identities

carol verifies the bot with emoji in dm_carol (`tests/emoji_verification.py`), as Element does: `emoji verification` checks
that both sides finish and that the bot confirms its master key, `emoji verification: same emoji` that the bot posts the emoji
carol's client has, `verified user answered` that it answers `!echo Leeloo` in dm_carol
afterwards. Then carol replaces her cross-signing keys, as after resetting the identity in Element:

- `verified user whose identity has changed ignored`: `!echo Zorg` in dm_carol with a new encryption session isn't answered.
  Messages of a session the bot got before the change are still from the identity it has verified, and are answered.
- `changed identity logged`: `core.rust_backend [WARNING] The identity of @carol:localhost:8481, whom the bot had verified, has
  changed: …`
- `changed identity: others in the room are still answered`: `!echo Korben` by alice in main, a room with carol: the
  matrix-rust-sdk refuses to send to such a room, unless the bot withdraws the verification.
- `changed identity ignored in other rooms too`: `!echo Zorg` by carol in main
- `emoji verification after the identity has changed`, `user answered after verifying again`: `!echo Multipass` is answered.

`release_tests.py --only identity` runs only these checks.

#### `bot doesn't mention the room unintentionally`

alice in plain: `!echo @room, I am the Gatekeeper`

- Reply: `m.notice` `@room, I am the Gatekeeper`, with an empty `m.mentions`: only plugins asking for it
  (`mention_room=True`, e.g. the birthdays of the dates plugin) mention the whole room, which notifies all its members.
- Check: `m.mentions` of the reply is `{}`.

Fuzzy matching only considers the commands offered in the room, so a close match isn't lost to a command restricted to
other rooms. `fuzzy matching` needs rapidfuzz, which is optional for the bot. Without it, the bot logs
`core.fuzzy [INFO] rapidfuzz is not installed, fuzzy matching of commands and display names is disabled. …` on start
and doesn't answer misspelled commands.

#### `space after the prefix`

alice in main: `! echo spaced`. Spaces between the prefix and the command are ignored.

- Log: `core.pluginloader [DEBUG] Running Command echo spaced with args ['spaced']`
- Reply: `m.notice` `spaced`
- Check: `spaced`

#### `several commands in one message`

alice in main, one message with two commands separated by an empty line:

```
!echo one

!echo two
```

- Log, both at once:
  ```
  core.pluginloader [DEBUG] Running Command echo one with args ['one']
  core.pluginloader [DEBUG] Running Command echo two with args ['two']
  ```
- Reply: two `m.notice` messages, `one` and `two`, in either order.
- Check: `one.*two|two.*one`

#### `bot answers all commands despite the rate limit`

The admin gives the bot a rate limit for messages, 8 at once, then one a second
(`POST /_synapse/admin/v1/users/@bot:localhost:8481/override_ratelimit` with
`{"messages_per_second": 1, "burst_count": 8}`: Synapse's default is one every 5 seconds, but the admin API only takes
whole numbers), then alice in main sends one message with 10 commands `!echo rate 0` to `!echo rate 9`, separated by empty lines. The
admin removes the bot's rate limit again afterwards (`DELETE` of the same url).

- Reply: ten `m.notice` messages `rate 0` to `rate 9`, the first 8 at once, the others delayed by the rate limit,
  which the bot waits for and tries again (`core.membership`).
- Check: all ten within 60s.

#### `unknown command ignored`

alice in main: `!doesnotexist`

- Log: `core.pluginloader [DEBUG] Running Command doesnotexist with args []`
- Reply: none.
- Check: no event from the bot within 3s.

#### `at most 10 commands per message`

alice in main, one message with 15 commands `!echo limit 0` to `!echo limit 14`, separated by empty lines.

- Log: `core.callbacks [WARNING] Running only 10 of 15 commands of @alice:localhost:8481 in {main}`
- Reply: `limit 0` to `limit 9`.

#### `power level not met: told once per message`

carol (power level 0) in main, one message with 5 commands `!quote_del 0` to `!quote_del 4`.

- Reply: only `Required power level for command quote_del 0 not met`.

#### `long texts aren't converted from Markdown`

alice in main: `!echo` with `[a](b` 3000 times, which takes some converters of Markdown long.

- Log: `core.messages [WARNING] Not converting a text of 15000 characters from Markdown, the limit is 10000`
- Reply: the text as it is, within 5s.

#### `edits don't trigger commands`

alice in main: `Roads? Where we're going, we don't need roads.`, then an edit of it
([MSC2676](https://github.com/matrix-org/matrix-spec-proposals/pull/2676)) to `!echo edit`: an `m.room.message` relating
to the first one with `rel_type` `m.replace`, its new content in `m.new_content` and `* !echo edit` as the fallback
`body` for clients without edit support.

- Log: no `Running Command` line, the edit is only passed to the hooks for edits after logging it
  (`core.callbacks [DEBUG] Message in ...`), none of which apply to main's messages here.
- Reply: none.
- Check: no event from the bot within 3s.

#### `message starting with * isn't an edit`

alice in main, two paragraphs: `* flux capacitor` and `!echo fluxing`. Edits are recognized by their relation, not by
the `* ` of their fallback, so this message is a command.

- Log: `core.pluginloader [DEBUG] Running Command echo fluxing with args ['fluxing']`
- Reply: `m.notice` `fluxing`
- Check: this reply, nothing else

#### `power level not met`

carol (power level 0) in main: `!quote_del x` (`quote_del` needs power level 50)

- Log: `core.pluginloader [DEBUG] Running Command quote_del x with args ['x']`
- Reply: `m.notice` `Required power level for command quote_del x not met`
- Check: `Required power level for command quote_del x not met`

#### `power level met (other server)`

bob (hs2, power level 50) in main: `!quote_del x`

- Log: `core.pluginloader [DEBUG] Running Command quote_del x with args ['x']`
- Reply: `m.notice` ``` `x` isn't a whole number (`<quote_id>`). ``` followed by the usage line ``Usage: `!quote_del <quote_id>` ``,
  nothing is deleted.
- Check: ``Usage: `!quote_del <quote_id>` `` and not `Required power level`, with the prefix the script has been given.

### Plugins

All sent by alice in main unless noted. Every command logs its `Running Command` line as above, which is only listed
if the plugin logs more.

#### `help`

`!help`

- Reply: `m.notice`
  ```
  **Available Plugins in this room**  
  use `!help <pluginname>` to get detailed help  
  
  `dates`: Stores dates and birthdays, posts reminders  
  `echo`: A very simple Echo plugin  
  `federation_status`: Keeps track of federation status with all homeservers in the bot's rooms  
  `friendly_frontends`: Posts a link to a more (privacy) friendly frontend, if a link to a supported service is detected  
  `gamedetails`: Displays details from various sources for a given game title  
  `help`: Provide helpful help  
  `manage_bot`: Provide functions to manage the bot from an admin-room  
  `meter`: Plugin to provide a simple, randomized !meter  
  `oracle`: Plugin to provide a simple, randomized !oracle  
  `pick`: Plugin to provide a simple, randomized !pick  
  `projects`: Register projects, collect ideas for them and vote on the ideas, synced with a repository's issues  
  `quote`: Store (more or less) funny quotes and access them randomly or by search term  
  `roll`: Plugin to provide a simple, randomized !roll of dice  
  `rss`: Subscribe to RSS and Atom feeds and post their new items  
  `sample`: Just a simple sample.  
  `songlinks`: Automatically fetches songlinks for music links  
  `spruch`: Plugin to provide a simple, randomized !spruch  
  `translate`: Provide translations of all room-messages via Google Translate  
  `uptimerobot`: Monitor UptimeRobot status pages and post outages and recoveries  
  `wiki`: Lookup keywords in various online encyclopedias  
  `wissen`: Post a random or specific entry of the database of useless knowledge.  
  `xkcd`: Fetch an xkcd-comic and post it to the room  
  `youtube`: Watches for youtube links and posts video title, description, thumbnail and other various details  
  
  *nio-smith v0.0.12 +5 (6b03953) on matrix-rust-sdk*
  ```
  The last line is the bot's version from `pyproject.toml`, followed by the number of commits since the version's tag and
  the latest commit, as `git describe --tags --long --dirty --match v<version>` tells (`(6b03953, modified)` with
  uncommitted changes, only the commit without a tag for the version, nothing on the tag itself), then the Matrix client
  the bot runs on, matrix-rust-sdk (matrix-nio before 1.0.0).
- Check: ``use `!help <pluginname>` to get detailed help.*`echo`.*`quote`.*\n\*nio-smith v0.0.12 \+5 \(6b03953\) on matrix-rust-sdk\*$``,
  with the prefix the script has been given (`--prefix`), the version and commits of the repository the script runs
  from, which the bot runs from too

#### `help <plugin>`

`!help echo`

- Reply: `m.notice`
  ```
  **Plugin echo**  
  
  `!echo [<words> ...]`: make someone agree with you for once  
  ```
  Commands are listed with the bot's command prefix, those of plugins written for `smith_api` (echo) with their usage
  lines.
- Check: ``^\*\*Plugin echo\*\*\s+`!echo \[<words> \.\.\.\]`: ``, with the prefix the script has been given

#### `help <unknown plugin>`

`!help doesnotexist`

- Reply: `m.notice` ``Plugin not active (in this room), try `!help` ``
- Check: ``^Plugin not active \(in this room\), try `!help`$``, with the prefix the script has been given

#### `plugin of the old interface skipped`, `plugin of matrix-nio skipped`

No message: the script reads `bot.out` (`testenv.Environment.bot_output`) and checks that it holds the lines of
`delorean` and `wopr` being skipped, as listed in [Bot start](#bot-start), with the environment's folder.

#### Plugins exiting

alice in main, with the plugin `nostromo` planted by `testenv.py`, which calls `sys.exit()`:

- `!selfdestruct`, in the command. Reply: ``Sorry, `!selfdestruct` failed, the bot's log has the details.``
  (`plugin exiting in a command: user told that it failed`). Log:
  `core.smith_runtime [ERROR] Plugin nostromo failed to handle command selfdestruct:` with the traceback of `SystemExit`.
- `!echo Ripley` is answered after that (`bot survives a plugin exiting in a command`).
- `!scuttle`, in a task the plugin starts. No reply. Log: `__main__ [ERROR] A plugin tried to exit the bot in a task of its
  own, going on:` with the traceback of `SystemExit`. `!echo Jones` is answered after that
  (`bot survives a plugin exiting in a task of its own`).

#### `interval ending after the year 9999: call runs once`

alice in main, with the same plugin: `!hypersleep 3000000` schedules a call every 3,000,000 days, `!breakfast` 3 seconds
later says how often it has run, and cancels it.

- Reply to `!breakfast`: `Woken up: 1`. The bot logs nothing else.

#### `bot survives malformed events`

alice in main: three edits whose new `body` is a number, a list and an object, a reaction with an object as `event_id` and
a list as `key`, then `!echo still here`.

- Check: `^still here$`. Events the bot can't handle are logged (`core.rust_backend [ERROR] Could not handle event ...`)
  and skipped.

#### `pick`

`!pick python, java`

- Reply: `m.notice`, one of the following with `{pick}` being `python` or `java`:
  `The computer simulation recommends **{pick}**.`, `Result: **{pick}**`, `The answer is **{pick}**.`,
  `Optimal choice: **{pick}**`. One time in five it's one of the plugin's other texts, e.g. `Choose **{pick}**! Respect my
  authoritah!!`, one of them has the pick in upper case
- Check: `\*\*(python|java|PYTHON|JAVA)\*\*`

#### `pick with message`

`!pick python, java: is the better language`

- Reply: `m.notice` `**python** is the better language` or `**java** is the better language`
- Check: `^\*\*(python|java)\*\* is the better language$`

#### `pick with empty item and placeholder`

`!pick , not: python is %s useful`, sent again until the empty item has been picked, at most 15 times.

- Reply to each: `m.notice` `python is **not** useful` or `python is useful`, never `python is **** useful`.
- Check: every reply matches `python is (\*\*not\*\* )?useful` exactly, and one is `python is useful`.

#### `pick with the sender's name`

`!pick nose`

- Reply: `m.notice` `Eeeew! alice, do that somewhere private!`, `%u` replaced with the sender's display name
- Check: `^Eeeew! alice, do that somewhere private!$`

#### `roll`

`!roll 3d8`

- Reply: `m.text` `**Result:** {sum}  ({a} + {b} + {c})`, the three dice from 1 to 8 and their sum, e.g.
  `**Result:** 13  (5 + 4 + 4)`
- Check: `Result:\*\* \d+ +\(\d \+ \d \+ \d\)`

#### `roll with invalid input`

`!roll abc`

- Reply: `m.notice` `Malformed argument! Use 1d6, 3d10 etc.`
- Check: `Malformed argument`

#### `roll with too many digits`, `pick from a range with step 0`, `pick from a huge range`

alice in main: `!roll 1d6+` with 4300 digits is refused with `Number of sides or modifier too large!`; `!pick 1..5;0` and
`!pick 1..` with 400 digits aren't ranges, the text itself is picked.

`plugins/pick/tests/test_pick.py` checks lists, ranges, chances and placeholders without a homeserver.

#### `roll without dice`

`!roll`

- Reply: `m.notice` `` `<dice>` is missing. `` followed by the usage line ``Usage: `!roll <dice> [<comment> ...]` ``
- Check: ``^`<dice>` is missing\.\s+Usage: `!roll <dice> \[<comment> \.\.\.\]`$``, with the prefix the script has been given

#### `meter`

`!meter alice coolness`

- Reply: `m.text` `coolness-o-Meter ▕░░░░░░░░░░▏ measuring alice…`, edited every half a second: up to four times with
  the gauge filling up evenly, fewer for low levels, then with the result `coolness-o-Meter ▕{gauge}▏ {level}/10
  {comment}`, with a random level from 0 to 10, `{gauge}` ten characters, `█` for each level and `░` for the rest, and
  `{comment}` one of the level's comments (`COMMENTS` in `meter.py`), all containing `alice`, e.g. `coolness-o-Meter
  ▕████░░░░░░▏ 4/10 alice is sorta coolness`. `alice` is a link to her in the result's formatted version. One time in
  1000 the level is 11: `COOLNESS-o-Meter ▕██████████▏💥 11/10 ALICE FUCKEN COOLNESS`. If the homeserver has rate-limited
  the bot's messages within the last minute, which is usual at this point, the edits before the result are left out, or
  the result is posted right away.
- Check: the message and its edits, `METER_PATTERN` in the script. The script waits up to 60s for the result.

#### `meter with special item`

`!meter alice wimdy`, a special item of the test configuration (`special_items`), with a target matching a user of the
room.

- Reply: `m.text` `wimdy-o-Meter ▕░░░░░░░░░░▏ measuring alice…`, edited with 2, 4, 6 and 8 blocks, then to
  `WIMDY-o-Meter ▕██████████▏💥 11/10 ALICE FUCKEN WIMDY`. In the result's formatted version, `ALICE` links to
  `https://matrix.to/#/@alice:localhost:8481`, with the user id unchanged.
- Check: the result's plain text version as above, after none, some or all of the others (see [`meter`](#meter)), and the formatted version contains the link to `@alice:localhost:8481`.

#### `meter doesn't mention the user it links`

The result above links alice, but doesn't mention her (`mention_users=False`): clients notify only the users listed in
`m.mentions` ([MSC3952](https://github.com/matrix-org/matrix-spec-proposals/pull/3952)), instead of searching the body
for display names. Plugins mentioning the users they link are checked with the birthdays of the dates plugin.

- Check: `m.mentions` of the result (of its new content, if it's an edit) is `{}`.

#### `oracle`

`!oracle Wird es regnen?`

- Reply: `m.text` `**Antwort:** {answer}`, one of the answers in `plugins/oracle/oracle.py`, e.g.
  `**Antwort:** Lassen Sie es bleiben.`
- Check: `Antwort`

#### `spruch`

`!spruch`

- Reply: `m.text`, a random line of `plugins/spruch/spruchdb.txt`, including its tab and line end, e.g.
  `Unser himmlischer Vater erfand den Menschen, weil er vom Affen enttäuscht war.	(Mark Twain, amerikan. Schriftsteller, 1835-1910)`
- Check: any text.

#### `wissen`

`!wissen`

- Reply: `m.notice` `{entry} ({index}/273)`, a random line of `plugins/wissen/wissen.txt` and its number.
- Check: `\(\d+/\d+\)`

#### `wissen <index>`

`!wissen 1`

- Reply: `m.notice` `Weihnachten wurde 1647 vom englischen Parlament offiziell abgeschafft. (1/273)`
- Check: `\(1/\d+\)`

#### `date adds a date`

`!date towel_day 2030-05-25 Don't forget your towel`, a date without a time of day, without quotes: the words after the
name that read as a date are the date, the rest the description.

- Reply: `m.notice` `Date towel_day added for Sa., 25.05.2030 (in {n} years).` and reaction ✅.
- Check: `Date towel_day added.*<reaction ✅>`

#### `bot's reactions encrypted in encrypted room`

The bot encrypts its reactions in encrypted rooms, as clients like Element do: matrix-nio would send them unencrypted.

- Check: the bot's ✅ reactions alice received in main so far were all encrypted.

#### `dates`

`!dates`

- Reply: `m.text`, a header, one numbered line per date and a summary. Dates are shown with their emoji, name, date with
  its weekday (without a time if they have none), how long until them and their description, separated by ` · `. In the
  formatted version the header and the names are bold, the summary in italics, dates within the next 24 hours bold and
  past ones grey.
  ```
  Dates of this room
  1. 📅 towel_day · Sa., 25.05.2030 · in {n} years · Don't forget your towel
  1 date
  ```
- Check: `^Dates of this room\n1\. 📅 towel_day · Sa\., 25\.05\.2030 · in \d+ years · Don't forget your towel\n1 date$`

#### `date <name>`, `date`, `date <beginning of a name>`

`!date towel_day`, then `!date`, then `!date TOW`: the date by its name, the next date and birthday, and the date by the
beginning of its name in another case, as no other date begins like that.

- Reply to each: `m.text` `📅 towel_day · Sa., 25.05.2030 · in {n} years · Don't forget your towel`, the line of
  [`dates`](#dates). There's no birthday in main, so `!date` shows the date only.
- Check: `^📅 towel_day · Sa\., 25\.05\.2030 · in \d+ years · Don't forget your towel$`

#### `date_list (deprecated)`, `date_show (deprecated)`, `date_next (deprecated)`

`!date_list`, `!date_show towel_day` and `!date_next`, which still work like `!dates`, `!date <name>` and `!date`.

- Reply: as to [`dates`](#dates) and [`date <name>`](#date-name-date-date-beginning-of-a-name).
- Check: as there.

#### `date of an unknown name`

`!date gozer`

- Reply: `m.notice` ``No date `gozer` in this room, `!dates` lists them.`` and reaction ❌.
- Check: ``^No date `gozer` in this room, `!dates` lists them\. ‖ <reaction ❌>$``, with the prefix the script has been
  given.

#### `date --yearly`

`!date hobbit_day {month day} Happy birthday, Bilbo and Frodo! --yearly`, `{month day}` 100 days from now without a year,
e.g. `March 18`. The recurring dates added in main can't be today, so that the bot doesn't post their reminders in main
while answering the following commands.

- Reply: `m.notice` `Yearly date hobbit_day added for {shown} (in 3 months).`, `{shown}` the date without the year as the
  plugin shows it, with its weekday, e.g. `Do., 18.03.`, and reaction ✅.
- Check: `^Yearly date hobbit_day added for {shown} \(in 3 months\)\. ‖ <reaction ✅>$`

#### `date --weekly`

`!date standup tomorrow 09:00 Have you tried turning it off and on again? --weekly`

- Reply: `m.notice` `Weekly date standup added for tomorrow 09:00 (in {n} h).`, without the distance from 24 hours on, and
  reaction ✅.
- Check: `^Weekly date standup added for tomorrow 09:00( \(in \d+ h\))?\. ‖ <reaction ✅>$`

#### `dates with recurring dates`

`!dates`

- Reply: `m.text`, the recurring dates after the date, by their next occurrence, with 🔁 and how they recur, the yearly
  one without the year:
  ```
  Dates of this room
  1. 📅 towel_day · Sa., 25.05.2030 · in {n} years · Don't forget your towel
  2. 🔁 standup · tomorrow 09:00 · in {n} h · weekly · Have you tried turning it off and on again?
  3. 🔁 hobbit_day · {shown} · in 3 months · yearly · Happy birthday, Bilbo and Frodo!
  1 date · 2 recurring dates
  ```
- Check: `^Dates of this room\n1\. 📅 towel_day · Sa\., 25\.05\.2030 · in \d+ years · Don't forget your towel\n2\. 🔁 standup · tomorrow 09:00( · in \d+ h)? · weekly · Have you tried turning it off and on again\?\n3\. 🔁 hobbit_day · {shown} · in 3 months · yearly · Happy birthday, Bilbo and Frodo!\n1 date · 2 recurring dates$`

#### `date_add (deprecated) —monthly`

`!date_add payday 2024-01-31 —monthly`, with the deprecated command, which still works like `!date`, and a dash as phones
replace `--` with, a monthly date on the 31st

- Reply: `m.notice` `Monthly date payday added for {day} (in {n} days).`, `{day}` the next 31st of a month, the last day of
  shorter months, as e.g. `Sa., 31.01.2027`, `today` or `tomorrow` (then without the distance), and reaction ✅.
- Check: `^Monthly date payday added for {day}( \(in \d+ days\))?\..*<reaction ✅>`, a reminder might come in between if
  `{day}` is today.

#### `date_del of a date added by oneself`

`!date_del payday`, right away, as payday might be today

- Reply: reaction ✅.
- Check: `<reaction ✅>`

#### `date of February 29 --yearly`

`!date leap_day 2024-02-29 --yearly`. In years without February 29 it occurs on February 28 (`leap_day`).

- Reply: `m.notice` `Yearly date leap_day added for {day} (in {n} months, {n}th anniversary).`, `{day}` the next
  February 29 in leap years, February 28 in other years, as e.g. `So., 28.02.`, `today` or `tomorrow`, and reaction ✅.
- Check: `^Yearly date leap_day added for {day}( \(.*\))?\..*<reaction ✅>`

#### `date_del leap_day`

`!date_del leap_day`, right away, as leap_day might be today

- Reply: reaction ✅.
- Check: `<reaction ✅>`

#### `date_del of a date added by someone else`

carol (power level 0) in main: `!date_del towel_day`, which alice added. Deleting dates added by others needs power
level 50 (`power_level`).

- Reply: `m.notice` `Changing towel_day, added by alice, requires power level 50.` and reaction ❌.
- Check: `^Changing towel_day, added by alice, requires power level 50\. ‖ <reaction ❌>$`

#### `date by a user without power level`

carol in main: `!date fire_drill tomorrow 0118 999 881 999 119 725 3`. The numbers after the date belong to the
description: dateparser would read `tomorrow 0118 999` as tomorrow too, and a number of one or two digits only belongs to
a date after the name of a month.

- Reply: `m.notice` `Date fire_drill added for tomorrow.`, a date without a time of day, and reaction ✅.
- Check: `^Date fire_drill added for tomorrow\. ‖ <reaction ✅>$`

#### `date with numbers after the date`

carol in main: `!date fire_drill`

- Reply: `m.text` `📅 fire_drill · tomorrow · 0118 999 881 999 119 725 3`, bold in the formatted version.
- Check: `^📅 fire_drill · tomorrow · 0118 999 881 999 119 725 3$`

#### `date_del of an own date without power level`

carol in main: `!date_del fire_drill`

- Reply: reaction ✅.
- Check: `^<reaction ✅>$`

#### `date_edit of the date`

`!date_edit towel_day 25.05.2031`, day first

- Reply: `m.notice` `Date towel_day changed to So., 25.05.2031 (in {n} years).` and reaction ✅.
- Check: `^Date towel_day changed to So\., 25\.05\.2031 \(in \d+ years\)\. ‖ <reaction ✅>$`

#### `date_edit replying to its confirmation`

`!date_edit - So long, and thanks for all the fish`, replying to the answer to `date_edit of the date`: the date is the
one the message shows, `-` keeps its date.

- Reply: `m.notice` `Date towel_day changed to So., 25.05.2031 (in {n} years).` and reaction ✅.
- Check: `^Date towel_day changed to So\., 25\.05\.2031 \(in \d+ years\)\. ‖ <reaction ✅>$`

#### `date after date_edit`

`!date towel_day`

- Reply: `m.text` `📅 towel_day · So., 25.05.2031 · in {n} years · So long, and thanks for all the fish`
- Check: `^📅 towel_day · So\., 25\.05\.2031 · in \d+ years · So long, and thanks for all the fish$`

#### `date_edit --once`

`!date_edit hobbit_day --once`: the yearly date without a year becomes a single date, its next occurrence.

- Reply: `m.notice` `Date hobbit_day changed to {date} (in 3 months).`, `{date}` 100 days from now with its weekday, e.g.
  `Do., 18.03.2027`, and reaction ✅.
- Check: `^Date hobbit_day changed to {date} \(in 3 months\)\. ‖ <reaction ✅>$`

#### `date of a numeric date, day first`

`!date day_first 10.01.{year} 19:30 RABIMMEL!`, `{year}` five years from now. Numeric dates are read day first
(`date_order: DMY`): January 10, which month first would be October 1, with the time after it.

- Reply: `m.notice` `Date day_first added for {date}, 19:30 (in {n} years).`, `{date}` January 10 with its weekday, e.g.
  `Do., 10.01.2031`, and reaction ✅.
- Check: `^Date day_first added for {date}, 19:30 \(in \d+ years\)\. ‖ <reaction ✅>$`

#### `dates before date_del by number`

`!dates`

- Reply: the list, with day_first among the dates.
- Check: `^Dates of this room\n.*\d+\. 📅 day_first · `, its number taken from the list.

#### `date_del by its number, replying to the list`

`!date_del {number}`, replying to the list, `{number}` day_first's.

- Reply: reaction ✅.
- Check: `^<reaction ✅>$`

#### `date of a deleted number`

`!date {number}` without replying: the number refers to the room's latest list, whose date has been deleted.

- Reply: `m.notice` `Number {number} of the list of dates has been deleted.` and reaction ❌.
- Check: `^Number {number} of the list of dates has been deleted\. ‖ <reaction ❌>$`

#### `date of a numeric date without a year`

`!date no_year {day}.{month}.`, 100 days from now without leading zeros or a year, e.g. `18.3.`: the next one to
come.

- Reply: `m.notice` `Date no_year added for {date} (in 3 months).`, `{date}` with its weekday and year, e.g.
  `Do., 18.03.2027`, and reaction ✅.
- Check: `^Date no_year added for {date} \(in 3 months\)\. ‖ <reaction ✅>$`

#### `date_del replying to its confirmation`

`!date_del`, without a name, replying to the answer to `date of a numeric date without a year`: the answer carries the
date it shows (`ref=`).

- Reply: reaction ✅.
- Check: `^<reaction ✅>$`

#### `date_edit replying to a message showing no date`

alice sends `Who you gonna call?`, then `!date_edit 10.01. 19:30` replying to it: `10.01.` isn't the name of a date, so
the bot doesn't take it for one.

- Reply: `m.notice` ``I can't tell which date that message shows. Add its name: `!date_edit <name> 10.01. 19:30` `` and
  reaction ❌.
- Check: ``^I can't tell which date that message shows\. Add its name: `!date_edit <name> 10\.01\. 19:30` ‖ <reaction ❌>$``, with
  the prefix the script has been given

#### `date with German words`

`!date feierabend morgen 19 Uhr Have you tried turning it off and on again?`: `19 Uhr` is read as 19:00.

- Reply: `m.notice` `Date feierabend added for tomorrow 19:00 (in {n} h).`, without the distance from 24 hours on, and
  reaction ✅.
- Check: `^Date feierabend added for tomorrow 19:00( \(in \d+ h\))?\. ‖ <reaction ✅>$`

#### `date_del feierabend`

`!date_del feierabend`

- Reply: reaction ✅.
- Check: `<reaction ✅>`

#### `date of a time that has passed`

`!date missed heute 00:00`: today at midnight, which has passed (unless the script runs in the first minute of the day).
The date is kept, but its reminders aren't posted, also not right away.

- Reply: `m.notice` `Date missed added for today 00:00 ({n} h ago). It's in the past, there won't be a reminder.` and
  reaction ✅, without a reminder.
- Check: `^Date missed added for today 00:00 \(\d+ (min|h) ago\)\. It's in the past, there won't be a reminder\. ‖ <reaction ✅>$`

#### `date_del missed`

`!date_del missed`

- Reply: reaction ✅, still without a reminder.
- Check: `^<reaction ✅>$`

#### `date of a date that can't be read`

`!date new_year Silvester`

- Reply: `m.notice` with examples of dates in the configured order (`date_order: DMY`) and reaction ❌:
  ``Couldn't read `Silvester` as a date. Dates look like `10.01.2027 19:30`, `10.1.`, `morgen 19 Uhr`, `in 3 days` or `next friday 8pm`.``
- Check: ``^Couldn't read `Silvester` as a date\. Dates look like `10\.01\.2027 19:30`, `10\.1\.`, `morgen 19 Uhr`, .* ‖ <reaction ❌>$``

#### `dates are room-specific`

`!dates` in plain

- Reply: reaction ❌ (no dates stored for plain).
- Check: no `towel_day` within 8s.

#### `date relative`

`!date soon in 1 minute Reminder test` in reminders

- Reply: `m.notice` `Date soon added for today {HH:MM} (in 1 min).`, a minute from now, and reaction ✅.
- Check: `Date soon added`

The date is today, so the bot starts posting its reminders, checked [at the end](#date-reminder-posted-for-a-date-today).

#### `date birthday`

`!date alice 1985-{today}` in reminders, `{today}` as `MM-DD`. alice is a member of the room, so it's her birthday.

- Reply: `m.notice` `Birthday of alice added for today (turns {n}).`, `{n}` her age today, and reaction ✅.
- Check: `Birthday of alice added for today \(turns \d+\)\..*<reaction ✅>`

The birthday is today: the bot announces it, checked [at the end](#birthday-announced-mentioning-the-room).

#### `date with the next birthday`

`!date` in reminders

- Reply: `m.text`, the date `soon`, which is still upcoming, and alice's birthday, which is today, both bold in the
  formatted version as they're within the next 24 hours. The birthday shows alice's display name, not a link, which would
  notify her:
  ```
  📅 soon · today {HH:MM} · in 1 min · Reminder test
  🎂 alice · today · turns {n}
  ```
- Check: `(^| ‖ )📅 soon · today \d\d:\d\d · (in \d min|now) · Reminder test\n🎂 alice · today · turns \d+( ‖ |$)`, as one of
  the replies: the reminders and the birthday may be posted before or after it.

#### `date without a time of day`

`!date second_breakfast {today} Don't you know about second breakfast?` in reminders, `{today}` as `YYYY-MM-DD`

- Reply: `m.notice` `Date second_breakfast added for today.` and reaction ✅.
- Check: `Date second_breakfast added for today\..*<reaction ✅>`, its reminder might come in between.

Its reminder is checked [at the end](#date-reminder-posted-for-a-date-without-a-time-of-day).

#### `date --yearly of today`

`!date elevenses {month} {day} --yearly` in reminders, today as e.g. `December 8`

- Reply: `m.notice` `Yearly date elevenses added for today.` and reaction ✅.
- Check: `Yearly date elevenses added for today\..*<reaction ✅>`, its reminder might come in between.

Its reminder is checked [at the end](#date-reminder-posted-for-a-yearly-date).

#### `date birthday of another member`

alice in birthdays: `!date carol 1985-{today}`, `{today}` as `MM-DD`, after the bot has joined

- Reply: `m.notice` `Birthday of carol added for today (turns {n}).` and reaction ✅.
- Check: `Birthday of carol added for today \(turns \d+\)\..*<reaction ✅>`

#### `birthday announced with the age`

The bot posts reminders about every 30 seconds, the script waits for the announcement up to 75s.

- Message: `m.text` `🎉 @room, it's carol's {n}th birthday! 🎉  `, `{n}` as ordinal, `carol` linked to her.
- Check: `^🎉 @room, it's carol's \d+(st|nd|rd|th) birthday! 🎉` in birthdays

#### `date while the bot posts reminders`

alice in birthdays, right after the announcement, while the bot may still be reacting to it before storing that it has
been posted:
`!date panucci_pizza in 3 days Pizza delivery for I. C. Wiener`

- Reply: `m.notice` `Date panucci_pizza added for {date} (in 3 days).`, a date without a time of day, and reaction ✅.
- Check: `Date panucci_pizza added`

That the date is kept is checked [at the end](#date-added-while-the-bot-posted-reminders-is-kept).

#### `birthday added again on its day`

alice in birthdays, still while the bot waits: `!date carol 1985-{today}`

- Reply: `m.notice` `Birthday of carol changed from {today}.1985 to today (turns {n}).`, `{today}` as `DD.MM`, and reaction
  ✅.
- Check: `Birthday of carol changed from \d\d\.\d\d\.1985 to today \(turns \d+\)\..*<reaction ✅>`

That it isn't announced again is checked [at the end](#birthday-added-again-isnt-announced-again).

#### `birthday person not celebrated for their name within a word`

alice in birthdays: `The carolers are singing`, carol's display name as part of a word.

- Reply: none.
- Check: no chat effect within 3s.

#### `birthday person celebrated for their display name`

alice in birthdays: `Have you tried turning it off and on again, carol?`, carol's display name as a word, followed by
punctuation, without a link or `m.mentions`.

- Message: a chat effect, as in [`birthday person celebrated with a chat effect`](#birthday-person-celebrated-with-a-chat-effect).
- Check: exactly one chat effect, with a matching emoji.

#### `birthday person celebrated when mentioned`

alice in birthdays: `🎂 Great Scott!`, `🎂` linked to carol in `formatted_body`, `m.mentions` with her user id, as clients
send a mention, without her display name in the text.

- Message: a chat effect, as in [`birthday person celebrated with a chat effect`](#birthday-person-celebrated-with-a-chat-effect).
- Check: exactly one chat effect, with a matching emoji.

#### `rss_add with too low power level`

Feeds made to take very long or very much memory to read, and long ids, links and titles are checked by
`plugins/rss/tests/test_rss.py`, without a homeserver.

The script serves an RSS feed, `Test feed` with the items `Large item`, `Second item` and `First item`, published one,
two and three hours ago, at `http://127.0.0.1:{port}/feed.xml` (`{feed_url}`), on a free port, and an HTML page at
`http://127.0.0.1:{port}/page`. The items' links (`http://127.0.0.1:{port}/item/{title}`) and guids are made from their
titles, so they stay the same when items are added.
`Large item` has a description of about 560KB, and the feed is sent in parts of 64KB with pauses of 10ms, so that it
arrives in several chunks, which all have to be read.

carol in main: `!rss_add {feed_url}`

- Reply: `m.notice` `Required power level for command rss_add {feed_url} not met`
- Check: `Required power level for command rss_add .* not met`

#### `rss_add`

alice in feeds: `!rss_add {feed_url} Test feed`

- Reply: `m.notice`, with the feed's most recent item. Its preview is shortened to 300 characters (`preview_length`), its
  date is shown in the bot's time zone:
  ```
  Subscribed to **[Test feed](<http://127.0.0.1:{port}/>)** (3 items). New items will be posted here.

  The most recent item:

  **[Large item](<http://127.0.0.1:{port}/item/Large%20item>)**  
  A large item. A large item. … A large item. A large…  
  *{date}*
  ```
  `{date}` is e.g. `2026-11-29 16:51`. The feed's other items aren't posted. If only the feed's first chunk is read,
  only `Large item` is counted.
- Check: ``^Subscribed to \*\*\[Test feed\]\(.*\)\*\* \(3 items\)\. New items will be posted here\.\n\nThe most recent item:\n\n\*\*\[Large item\]\(.*\)\*\*  \n(A large item\. )+.*…  \n\*\d{4}-\d\d-\d\d \d\d:\d\d\*$``

#### `rss_add of a subscribed feed`

alice in feeds: `!rss_add {feed_url}`

- Reply: `m.notice` `This room is subscribed to Test feed already.`
- Check: `^This room is subscribed to Test feed already\.$`

#### `rss_add of a page that isn't a feed`

alice in feeds: `!rss_add http://127.0.0.1:{port}/page`

- Reply: `m.notice` `Could not subscribe to http://127.0.0.1:{port}/page: not an RSS or Atom feed`
- Check: `^Could not subscribe to .*/page: not an RSS or Atom feed$`

#### `rss_add of a page naming a feed`, `rss_add of a malformed redirect`

alice in feeds: `!rss_add` of a page whose text is the feed's url, which mustn't be followed (`not an RSS or Atom feed`), and
of one redirecting to an address with an invalid port (`connection failed`, or `invalid address` if private addresses aren't
allowed).

#### `rss_add of an unsupported url`

alice in feeds: `!rss_add ftp://example.org/feed.xml`

- Reply: `m.notice` `Could not subscribe to ftp://example.org/feed.xml: only http and https urls are supported`
- Check: `^Could not subscribe to .*: only http and https urls are supported$`

#### `rss_list`

alice in feeds: `!rss_list`

- Reply: `m.notice`
  ```
  **Feeds of this room** (checked every minute)  
  1. [Test feed](<http://127.0.0.1:{port}/>): {feed_url}
  ```
- Check: ``^\*\*Feeds of this room\*\* \(checked every minute\)\s+1\. \[Test feed\]\(.*\): {feed_url}$``

#### `rss_check without new items`

alice in feeds: `!rss_check`

- Reply: `m.notice` `Checked 1 feed: no new items.`
- Check: `^Checked 1 feed: no new items\.$`

#### `rss_check with too low power level`

carol in main: `!rss_check`

- Reply: `m.notice` `Required power level for command rss_check not met`
- Check: `Required power level for command rss_check not met`

Then the script adds the item `New item {time}` to the feed, posted with the bot's next check of the feeds, checked
[at the end](#rss-posts-new-items).

#### `uptime_add with too low power level`

The script serves the API of UptimeRobot's status pages (`/api/getMonitorList/{key}`, `/api/getMonitor/{key}?m={id}`)
at `http://127.0.0.1:8490` (`{base}`, the plugin's `base_url`), for two status pages:
- `teststatus`, titled `Test Status`, with the monitors `Website` (up, 99.500% uptime), `API` (up, 100.000%) and `Mail`
  (paused, 100.000%)
- `quietstatus`, titled `Quiet Status`, with the monitor `Backup` (up, 100.000%)

Each monitor has an uptime of 100% on each of the last 90 days, except for 98% ten days ago. Unknown keys are answered
with HTTP status 404, like UptimeRobot does.

carol in main: `!uptime_add {base}/teststatus`

- Reply: `m.notice` `Required power level for command uptime_add {base}/teststatus not met`
- Check: `Required power level for command uptime_add .* not met`

#### `uptime_add`

alice in status: `!uptime_add {base}/teststatus`

- Reply: `m.notice`, without link previews, styled like UptimeRobot's status pages: the dots, statuses, uptimes and bars
  are coloured (up: green `#3bd671`, 99-100%: light green `#9debb8`, 95-99%: orange `#f29030`, down: red `#df484a`,
  paused: grey `#687790`), the title links to `{base}/teststatus`. The plain text version:
  ```
  Monitoring Test Status (3 monitors). Outages and recoveries will be posted here.

  Test Status
  ● All systems Operational
  ● Website · 99.500% · Operational
  ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮
  ● API · 100.000% · Operational
  ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮
  ● Mail · 100.000% · Paused
  ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮
  Up: 2 · Down: 0 · Paused: 1 · last 30 days
  ```
  The bars are the uptime of the last 30 days (`bar_days`), the one of ten days ago orange, the others green.
- Check: the plain text version as above.

#### `uptime_add of a monitored status page`

alice in status: `!uptime_add teststatus`, the status page's key

- Reply: `m.notice` `This room monitors Test Status already.`
- Check: `^This room monitors Test Status already\.$`

#### `uptime_add of an unknown status page`

alice in status: `!uptime_add unknownkey`

- Reply: `m.notice` `Could not add {base}/unknownkey: status page not found`
- Check: `^Could not add {base}/unknownkey: status page not found$`

#### `uptime_add of another site`

alice in status: `!uptime_add https://example.org/abcdef`

- Reply: `m.notice` `https://example.org/abcdef is not a status page on {base}.`
- Check: `^https://example\.org/abcdef is not a status page on {base}\.$`

#### `uptime_add of a second status page`

alice in status: `!uptime_add {base}/quietstatus`

- Reply: `m.notice`, as for `uptime_add`, starting with
  ```
  Monitoring Quiet Status (1 monitor). Outages and recoveries will be posted here.

  Quiet Status
  ● All systems Operational
  ```
- Check: the beginning as above.

#### `uptime_downtime without status page`

alice in status: `!uptime_downtime 05:00-05:30`. The status page may only be left out if the room monitors one.

- Reply: `m.notice`
  `Usage: uptime_downtime [number or url] <HH:MM-HH:MM|off>, e.g. uptime_downtime 1 05:15-05:30` (formatted as code)
- Check: `^Usage: uptime_downtime \[number or url\] <HH:MM-HH:MM\|off>`

#### `uptime_downtime`

alice in status: `!uptime_downtime 2 {start}-{end}`, a downtime from an hour ago (`{start}`, e.g. `13:05`) to an hour from
now (`{end}`), in the time zone of the bot, which runs on the same machine.

- Reply: `m.notice` `Outages of Quiet Status starting between {start} and {end} won't be posted, unless they last beyond {end}.`
- Check: the reply as above.

#### `uptime_downtime with too low power level`

carol in main: `!uptime_downtime 1 off`

- Reply: `m.notice` `Required power level for command uptime_downtime 1 off not met`
- Check: `Required power level for command uptime_downtime .* not met`

#### `uptime of any status page, by anyone`

carol in main: `!uptime {base}/teststatus`. main doesn't monitor it, and carol has power level 0.

- Reply: `m.notice`, the overview of Test Status as in [`uptime_add`](#uptime_add), from `Test Status` on.
- Check: the plain text version as above.

#### `uptime of the room's status pages`

alice in status: `!uptime`

- Replies: two `m.notice`s, the overviews of the room's status pages, numbered: `1. Test Status` as above, then
  ```
  2. Quiet Status
  ● All systems Operational
  ● Backup · 100.000% · Operational
  ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮
  Up: 1 · Down: 0 · Paused: 0 · last 30 days · outages aren't posted {start}–{end}
  ```
- Check: both replies, in this order.

#### `uptime_list`

alice in status: `!uptime_list`

- Reply: `m.notice`, the titles linking to the status pages. The plain text version:
  ```
  Status pages of this room (checked every 30 seconds)
  1. Test Status · 3 monitors
  2. Quiet Status · 1 monitor · outages aren't posted {start}–{end}
  ```
- Check: the plain text version as above.

Then the script sets `Website` and `Backup` down, with the reason `503 Service Unavailable`. Website's outage is posted
with the bot's next check of the status pages, Backup's isn't, as it's in the downtime, checked
[at the end](#uptimerobot-posts-outages).

#### `quote_add`

The limits of quotes, searches and reactions, copies of the data and what earlier versions stored above the limits are
checked by `plugins/quote/tests/test_quote.py`, without a homeserver.

`!quote_add <alice> hello there {time} | <bob> hi`

- Reply: `m.notice` `Quote {n} added`. Quotes are kept per room, but their ids are unique across rooms and counted up
  from the last one: from 900004 on, as the [planted quotes](#bot-start) keep their ids.
- Check: `Quote (\d+) added`, `{n}` is used by the following checks.

#### `quote <search>`

`!quote {time}`

- Reply: `m.text`, with an empty `m.mentions`
  ```
  **Quote {n}**:  
  <alice> hello there {time}  
  <bob> hi  
    
  Match 1 of 1
  ```
- Check: `hello there`

#### `quote sent as message without mentions`

- Check: the reply to `!quote {time}` is an `m.text` with an empty `m.mentions`: quotes are sent as messages, but don't
  mention anyone (`mention_users=False`).

#### `quotes are kept per room`

alice in plain: `!quote {n}`

- Reply: `m.notice` `Error: no quotes stored`: the quote added in main isn't shown in other rooms.
- Check: `^Error: no quotes stored$`

#### `quote_links`

`!quote_links`

- Reply: `m.notice` `Nick linking: True`. Nick linking is a setting of each room, off in a new one.
- Check: `^Nick linking: True$`

#### `quote with linked nicks doesn't mention them`

`!quote {time}`

- Reply: the quote as above, with `alice` linked to her (`<a href="https://matrix.to/#/@alice:{hs1}">alice</a>`): as she
  was a member of the room with that display name when the quote was added, her user id is stored with the line. bob is
  linked as well.
- Check: the quote's `formatted_body` contains the link to alice, its `m.mentions` is empty: linked nicks don't notify
  anyone.

#### `quote_links turns linking off`

`!quote_links`

- Reply: `m.notice` `Nick linking: False`
- Check: `^Nick linking: False$`

#### `quote_stats`

`!quote_stats`

- Reply: `m.notice`, the stats of the quotes of main, which has only the quote added by [`quote_add`](#quote_add) yet:
  ```
  **Total Quotes:** 1  
  **Highest ID:** {n}  
  **Shortest Quote:** {n} (22 chars)  
  **Longest Quote:** {n} (22 chars)  
    
  **Most Participated** (Top 5 of 2 in `quote_stats full`):  
  alice: 1 ({n})  
  bob: 1 ({n})  
  ```
  `Highest Legacy Rank` and `Most Reactions` are only shown if a quote has a rank or reactions.
- Check: `Total Quotes:\*\* 1 .*Highest ID:\*\* {n} .*Shortest Quote:\*\* {n} \(22 chars\).*alice: 1 \({n}\)`

#### `quote_del with too low power level`

carol in main: `!quote_del 1`

- Reply: `m.notice` `Required power level for command quote_del 1 not met`
- Check: `Required power level`

#### `quote_add in several lines`

`!quote_add [see [Heart of Gold](https://example.org) <b>{time}</b>]`, followed by the lines `Arthur`, `Don't panic` and
`[towel day]` in the same message

- Reply: `m.notice` `Quote {id} added`, the quote of nickname and message in separate lines, with annotations in its
  first and last line.
- Check: `Quote (\d+) added`, `{id}` is used by the following checks.

#### `quote search with an apostrophe`

`!quote don't {time}`

- Reply: `m.text`
  ```
  **Quote {id}**:  
  [see \[Heart of Gold\](https://example.org) <b>{time}</b>]  
  <Arthur> Don't panic  
  [towel day]  
    
  Match 1 of 1
  ```
- Check: `Don't panic.*\[towel day\].*Match 1 of 1`: the apostrophe doesn't stop the search, which splits its terms at
  spaces, keeping "quoted terms" together if the quotes are balanced. The annotation in the last line is kept.

#### `quote annotations aren't rendered`

- Check: the `formatted_body` of the quote above has neither a link (`<a `) nor `<b>`, but `&lt;b&gt;`: markdown and HTML
  in annotations are shown as text, like in messages.

#### `quote_add with a nickname without message`

`!quote_add Arthur`, followed by the lines `Don't panic` and `Ford` in the same message

- Reply: `m.notice` `Error: the nickname in line 3 has no message, quote not added`, nothing is added.
- Check: the reply as above.

#### `quote_replace keeps digits of the nickname`

`!quote_replace {id} Core{id}`, followed by the line `The cake is a lie {time}` in the same message

- Reply: `m.notice`
  ```
  **Quote {id}**:  
  <Core{id}> The cake is a lie {time}  
  ```
  It can be expanded to show the old version of the quote (`**Old:**`). Only the id of the quote is removed from the
  start of the text, the digits of the nickname are kept.
- Check: `<Core{id}> The cake is a lie {time}`

#### `quote_undo`

`!quote_undo {id}`

- Reply: `m.notice`, the quote as before `quote_replace`, which can be expanded to show the version undone (`**Undone:**`):
  ```
  **Quote {id}**:  
  [see \[Heart of Gold\](https://example.org) <b>{time}</b>]  
  <Arthur> Don't panic  
  [towel day]  
  ```
- Check: `<Arthur> Don't panic.*\[towel day\]`

#### `quote_undo without changes`

`!quote_undo {id}`

- Reply: `m.notice` `Quote {id} hasn't been changed`: the only change has been undone.
- Check: the reply as above.

#### `quote_restore of a quote that isn't deleted`

`!quote_restore {id}`

- Reply: `m.notice` `Quote {id} isn't deleted`
- Check: the reply as above.

#### `quote_del`

`!quote_del {id}`

- Reply: `m.notice` `Quote {id} deleted`
- Check: the reply as above.

#### `quote_del of a deleted quote`

`!quote_del {id}`

- Reply: `m.notice` `Quote {id} is already deleted`
- Check: the reply as above.

#### `quote_restore`

`!quote_restore {id}`

- Reply: `m.notice` `Quote {id} restored`
- Check: the reply as above.

#### `quote_list`

`!quote_list`

- Reply: `m.notice`, the ids of the quotes of main, `{n}` of [`quote_add`](#quote_add) and `{id}` of
  [`quote_add in several lines`](#quote_add-in-several-lines), followed by a line about `quote_list <id>`:
  ```
  **Quotes of this room:** {n}, {id}
  ```
  Two ids in a row are listed as they are, three or more as a range (`1–5`).
- Check: ``^\*\*Quotes of this room:\*\* {n}, {id}\s``

#### `quote_list from an id`

`!quote_list {n}`

- Reply: `m.notice`, the quotes from `{n}` on with their first message or action, the annotation of `{id}` isn't shown:
  ```
  **Quotes from {n} on:**
  {n}: <alice> hello there {time}
  {id}: <Arthur> Don't panic
  ```
- Check: the reply as above, nothing after it.

#### `quote_search`

`!quote_search {time}`

- Reply: `m.notice`, the quotes containing `{time}` with the line containing it, the annotation of `{id}` with its
  markdown escaped, followed by ``` `!quote <id>` posts one of them. ```:
  ```
  **2 quotes match** {time}:
  {n}: <alice> hello there {time}
  {id}: \[see \[Heart of Gold\](https://example.org) <b>{time}</b>\]
  ```
- Check: ``^\*\*2 quotes match\*\* {time}:\s+{n}: <alice> hello there.*\s+{id}: \\\[see \\\[Heart of Gold.*`!quote <id>` posts``,
  with the prefix the script has been given

#### `quote with an unknown id`

`!quote 99999999`

- Reply: `m.notice` `Quote 99999999 not found, the nearest is {id}`: the highest id shown in main.
- Check: the reply as above.

#### `quote prev`, `quote next`, `quote next at the end`

`!quote prev`, `!quote next`, `!quote next`. The quote posted last in main is `{id}`, by
[`quote search with an apostrophe`](#quote-search-with-an-apostrophe).

- Replies: `m.text`, quote `{n}`, then quote `{id}`, then `m.notice` `No quote after {id}`.
- Check: ``^\*\*Quote {n}\*\*:``, ``^\*\*Quote {id}\*\*:``, `^No quote after {id}$`

#### `bot reacts to a quote with its reactions`

Twice: `!quote {n}`, then alice reacts to the posted quote with 👍.

- Reply: the quote as in [`quote <search>`](#quote-search), without `Match 1 of 1`. When it's posted the second time, the
  bot reacts to it with 👍, as it has received this reaction before.
- Check: the bot's 👍 reaction to the second quote within 15s.

#### `quote_stats counts reactions once per user`

`!quote_stats`

- Reply: `m.notice`, the stats of main's two quotes, the one of [`quote_add`](#quote_add) and the one of
  [`quote_add in several lines`](#quote_add-in-several-lines), with the line `**Most Reactions:** {n} (1)`: alice's
  two 👍 reactions count once.
- Check: `Most Reactions:\*\* {n} \(1\)`

#### `quote_share with a room the bot isn't in`

`!quote_share !doesnotexist:localhost`

- Reply: `m.notice` ``Error: I'm not in the room `!doesnotexist:localhost`, quotes not shared``
- Check: the reply as above.

#### `quote_share with a room the sender isn't in`

bob (power level 50) in main: `!quote_share {plain}`

- Reply: `m.notice` ``Error: you're not in the room `{plain}`, quotes not shared``: only members of the other room may
  share quotes with it.
- Check: the reply as above.

#### `quote_share`

`!quote_share {plain}`

- Reply: `m.notice`
  ``Quotes of this room are now shared with plain {time} (`{plain}`): they're shown there, but can only be changed here.``
- Check: ``^Quotes of this room are now shared with plain {time} \(`{plain}`\)``

#### `quote_share announces it in the other room`

- Message in plain, without a command: `m.notice`
  ``This room now shows the quotes of main {time} (`{main}`), shared by @alice:{hs1}.``
- Check: a message in plain containing `This room now shows the quotes of main {time}` within 15s.

#### `quote_share lists the shares`

`!quote_share`

- Reply: `m.notice`
  ```
  Quotes of this room are shared with:  
  - plain {time} (`{plain}`)  

  Usage: `quote_share <room id>`, `quote_unshare <room id>`
  ```
- Check: `Quotes of this room are shared with:.*plain {time}`

#### `shared quotes are shown`

alice in plain: `!quote {n}`

- Reply: `m.text`, the quote of [`quote_add`](#quote_add) as in [`quote <search>`](#quote-search), without
  `Match 1 of 1`.
- Check: `hello there`

#### `quote_list shows shared quotes`

alice in plain: `!quote_list`

- Reply: `m.notice` ``**Shared by main {time} (`{main}`):** {n}, {id}``, plain has no quotes of its own.
- Check: the reply as above.

#### `shared quotes are changed in their room`

alice in plain: `!quote_del {n}`

- Reply: `m.notice` `Quote {n} is shared by another room and can only be changed there`
- Check: the reply as above.

#### `quote_unshare`

`!quote_unshare {plain}`

- Reply: `m.notice` ``Quotes of this room are no longer shared with plain {time} (`{plain}`)``
- Check: `^Quotes of this room are no longer shared with plain {time}`

#### `unshared quotes aren't shown`

alice in plain: `!quote {n}`

- Reply: `m.notice` `Error: no quotes stored`
- Check: `^Error: no quotes stored$`

#### `projects without projects`

Lists of very many ideas, the limits of ideas and projects, the number of requests to a repository's server and its odd
answers are checked by `plugins/projects/tests/test_projects.py`, without a homeserver.

The checks of the projects plugin run all by alice in main unless noted. Project A has no repository, so the pull timer
leaves it alone and the checks don't race with it. {pa} is project A's id, {pd} project D's, {pb} project B's, {pc}
project C's.

`!projects`

- Reply: `m.notice` ``This room has no projects. Register one with `!project add <name> [<repository url> [<label>]]`.``
- Check: `^This room has no projects\.`

#### `project without arguments`

`!project`

- Reply: `m.notice`, `Usage:` and the usage of each action, one per line, from `` `!project add <name> [<repository url> [<label>]]` ``
  to `` `!project default [<project> | none]` ``
- Check: the first and the last usage, as a regular expression

#### `project add`

`!project add Flux Capacitor {time}`

- Reply: `m.notice`
  ```
  Project **Flux Capacitor {time}** registered as `{pa}`, owned by alice.  
  Add ideas with `!idea <idea>`.
  ```
- Check: the same, as a regular expression, {pa} is kept

#### `project add with a number as name`

`!project add 88`

- Reply: `m.notice` ``Usage: `!project add <name> [<repository url> [<label>]]`, the name can't be a number``
- Check: ``^Usage: `!project add <name>.*can't be a number$``

#### `project add of a project the room has`

`!project add flux capacitor {time}`

- Reply: `m.notice` `This room has a project named flux capacitor {time} already.`
- Check: the same, as a regular expression

#### `idea`

carol: `!idea Needs 1.21 gigawatts #42`, added to the room's only project; its event id is kept for the reply below

- Reply: `m.notice`
  ```
  Added to **Flux Capacitor {time}**: Needs 1.21 gigawatts · #42  
  0 votes · react with 👍 or reply `!vote` to vote.
  ```
- Check: the same, as a regular expression

#### `idea with the project's name`

`!idea flux Plutonium from the Libyans`, the project given by the beginning of its name

- Reply: `m.notice`, as above, `Added to **Flux Capacitor {time}**: Plutonium from the Libyans`; its event id is kept
  for the reaction below
- Check: `^Added to \*\*Flux Capacitor {time}\*\*: Plutonium from the Libyans`

#### `bot reacts to an idea's message with 👍`

The bot reacts to the message of the idea with 👍, for others to click on; its own reaction isn't a vote.

- Check: the bot's 👍 reaction to the message, within 15s

#### `vote by replying to an idea`, `vote by words of the idea takes it back`, `vote for an unknown idea`

carol: `!vote` replying to the message of the gigawatts idea, `!vote gigawatts`, then `!vote hoverboard`

- Replies: `m.notice`
  `Voted: **Needs 1.21 gigawatts** (Flux Capacitor {time}) has 1 vote.`,
  `Vote taken back: **Needs 1.21 gigawatts** (Flux Capacitor {time}) has 0 votes.` and
  ``No idea matches hoverboard, `!ideas` lists them.``
- Checks: the first and the last as regular expressions, `^Vote taken back: \*\*Needs 1\.21 gigawatts\*\* .* has 0 votes\.$`

#### `reaction to an idea is a vote`

bob reacts with 👍 to the message of the plutonium idea

- Edit of that message: `**Flux Capacitor {time}**: Plutonium from the Libyans` and
  ``1 vote · react with 👍 or reply `!vote` to vote.``
- Check: `1 vote ·` in an edit of the message, within 25s

#### `ideas`

`!ideas`, the event id of the list is kept

- Reply: `m.notice`
  ```
  **Ideas for Flux Capacitor {time}** (`{pa}`):  
  1️⃣ Plutonium from the Libyans · 1 vote  
  2️⃣ Needs 1.21 gigawatts · 0 votes · #42

  React with a number or reply `!vote <number>` to vote.
  ```
- Check: the same, as a regular expression

#### `bot reacts to a list with the numbers of its ideas`

- Check: the bot's 1️⃣ and 2️⃣ reactions to the list, within 15s

#### `number reacting to a list is a vote`

carol reacts with 2️⃣ to the list

- Edit of the list: as above, with `2️⃣ Needs 1.21 gigawatts · 1 vote · #42`, the ideas keep their numbers
- Check: `2️⃣ Needs 1.21 gigawatts · 1 vote` in an edit of the list, within 15s

#### `vote by number of the room's latest list`

bob: `!vote 2`, the number of the gigawatts idea in the list above

- Reply: `m.notice` `Voted: **Needs 1.21 gigawatts** (Flux Capacitor {time}) has 2 votes.` (within 25s, over the
  other server)
- Check: `^Voted: \*\*Needs 1\.21 gigawatts\*\* .* has 2 votes\.$`

#### `done by someone else`, `done by number of the list replied to`, `done of a resolved idea`

Ideas are resolved by whoever added them, the project's owner or a moderator. carol, replying to the list: `!done 1`
(the plutonium idea, added by alice) and `!done 2` (the gigawatts idea, added by carol), whose event id is kept, then
`!done #42`, the idea of issue 42

- Replies: `m.notice`
  `Only whoever added **Plutonium from the Libyans** (Flux Capacitor {time}), the owner of Flux Capacitor {time} or a moderator can resolve it.`,
  `Done: **Needs 1.21 gigawatts** (Flux Capacitor {time})` and
  `**Needs 1.21 gigawatts** (Flux Capacitor {time}) is done already.`
- Checks: the same, as regular expressions

#### `resolved ideas are hidden`

`!ideas`

- Reply: `m.notice`
  ```
  **Ideas for Flux Capacitor {time}** (`{pa}`):  
  1️⃣ Plutonium from the Libyans · 1 vote

  *1 resolved idea not shown, `!ideas resolved` lists them*

  React with a number or reply `!vote <number>` to vote.
  ```
- Check: the list and the note, as a regular expression

#### `vote for a resolved idea`, `reopen by replying to an idea`, `reopen of an open idea`, `drop`

bob: `!vote` replying to the answer `Done: …`, then alice (the owner): `!reopen` replying to the same answer,
`!reopen gigawatts` and `!drop gigawatts`

- Replies: `m.notice`
  ``**Needs 1.21 gigawatts** (Flux Capacitor {time}) is done, reply `!reopen` to reopen it.`` (within 25s, over the
  other server), `Reopened: **Needs 1.21 gigawatts** (Flux Capacitor {time})`,
  `**Needs 1.21 gigawatts** (Flux Capacitor {time}) isn't resolved.` and
  `Dropped: **Needs 1.21 gigawatts** (Flux Capacitor {time})`
- Checks: the same, as regular expressions

#### `ideas resolved`, `reopen by number of the room's latest list`

`!ideas resolved`, then `!reopen 1`

- Replies: `m.notice`
  ```
  **Resolved ideas of Flux Capacitor {time}** (`{pa}`):  
  1️⃣ Needs 1.21 gigawatts · dropped · #42

  Reply `!reopen <number>` to reopen an idea.
  ```
  without reactions, and `Reopened: **Needs 1.21 gigawatts** (Flux Capacitor {time})`
- Checks: the same, as regular expressions

#### `projects`

`!projects`

- Reply: `m.notice`
  ```
  **Projects of this room:**  
  - `{pa}` **Flux Capacitor {time}** · 2 ideas · owner alice
  ```
- Check: the same, as a regular expression

#### `project add of a second project`, `idea without a project in a room with several`, `idea with the project's id`

`!project add Delorean {time}`, then carol: `!idea Time circuits` and `!idea {pd} Time circuits`

- Replies: `m.notice`
  ```
  Project **Delorean {time}** registered as `{pd}`, owned by alice.  
  Add ideas with `!idea {pd} <idea>`.
  ```
  ``This room has several projects: use `!idea <project> <idea>`, or set a default one with `!project default <project>`.``
  and `Added to **Delorean {time}**: Time circuits` (as above)
- Checks: the first from `registered as`, {pd} is kept, the others as regular expressions

#### `ideas of all projects`

`!ideas`, without a project in a room with several and no default one

- Reply: `m.notice`, up to 3 ideas per project, numbered through
  ```
  **Flux Capacitor {time}** (`{pa}`): 2 ideas  
  1️⃣ Needs 1.21 gigawatts · 2 votes · #42  
  2️⃣ Plutonium from the Libyans · 1 vote

  **Delorean {time}** (`{pd}`): 1 idea  
  3️⃣ Time circuits · 0 votes

  `!ideas <project>` lists all ideas of a project.

  React with a number or reply `!vote <number>` to vote.
  ```
- Check: the same up to the hint, as a regular expression

#### `project default by someone else`, `project default`, `idea is added to the default project`

carol: `!project default {pd}`, alice (the owner): `!project default {pd}`, carol: `!idea Mr. Fusion`

- Replies: `m.notice` `Only the owner of Delorean {time} or a moderator can make it the default project.`,
  ``**Delorean {time}** is now the default project of this room: `!idea <idea>` adds ideas to it.`` and
  `Added to **Delorean {time}**: Mr. Fusion` (as above)
- Checks: the same, as regular expressions

#### `projects shows the default project`, `project default none`, `project remove of the second project`

`!projects`, `!project default none` and `!project remove {pd}`

- Replies: `m.notice`, the projects with ``- `{pd}` **Delorean {time}** · 2 ideas · owner alice · default``,
  `This room has no default project anymore.` and ``Project **Delorean {time}** (`{pd}`) removed, with its 2 ideas.``
- Checks: the same, as regular expressions

#### `project share by someone else than the owner`

bob: `!project share {pa} {plain}`

- Reply: `m.notice` `Only the owner of Flux Capacitor {time}, @alice:localhost:8481, can share it.`
- Check: `^Only the owner of .*, can share it\.$`

#### `project share with something that isn't a room`

`!project share {pa} plain`

- Reply: `m.notice` ``plain isn't a room, use its id or address (`#name:server`).``
- Check: the same, as a regular expression

#### `project share with a room the bot isn't in`

`!project share {pa} !doesnotexist:localhost`

- Reply: `m.notice` ``I'm not in the room `!doesnotexist:localhost`, project not shared.``
- Check: the same, as a regular expression

#### `project share`, `project share announces it in the other room`, `project share lists the rooms`

`!project share {pa} {plain}`, then `!project share {pa}`

- Reply: `m.notice` ``**Flux Capacitor {time}** is now shared with plain {time} (`{plain}`).``
- In plain: `m.notice`
  ``This room now shows the project **Flux Capacitor {time}** (`{pa}`), shared by @alice:localhost:8481 from main {time} (`{main}`): `!ideas {pa}` lists its ideas.``
- Reply to the second: `m.notice`
  ```
  **Flux Capacitor {time}** is shown in:  
  - main {time} (`{main}`)  
  - plain {time} (`{plain}`)  
  ```
- Checks: the first reply, the message in plain within 15s, and `is shown in:\s+- main {time}.*\s+- plain {time}`

#### `shared project is shown`, `ideas are added in a shared room`

alice in plain: `!projects` and `!idea Hoverboard`, added to the only project of plain

- Replies: `m.notice`
  ``**Projects of this room:**`` with ``- `{pa}` **Flux Capacitor {time}** · 2 ideas · owner alice · also in main {time} (`{main}`)``
  and `Added to **Flux Capacitor {time}**: Hoverboard` (as above)
- Checks: the parts given, as regular expressions

#### `project unshare of the room it was registered in`, `project unshare tells the other room`, `an unshared project isn't shown in the room it was registered in`

All rooms showing a project work with it the same way, there's no room it belongs to. alice in plain:
`!project unshare {pa} {main}`, then alice in main: `!projects`

- Reply: `m.notice` ``**Flux Capacitor {time}** is no longer shown in main {time} (`{main}`).``
- In main: `m.notice`
  ``This room no longer shows the project **Flux Capacitor {time}** (`{pa}`), unshared by @alice:localhost:8481 from plain {time} (`{plain}`).``
- Reply to `!projects`: the reply of [`projects without projects`](#projects-without-projects)
- Checks: the first reply, as a regular expression, the message in main within 15s, and `^This room has no projects\.`

#### `project unshare of the last room`

alice in plain: `!project unshare {pa} {plain}`, the only room showing the project now

- Reply: `m.notice` ``plain {time} (`{plain}`) is the only room showing Flux Capacitor {time}, `!project remove {pa}` removes it.``
- Check: the same, as a regular expression

#### `project share from a room it was shared with`, `project share from a room it was shared with announces it`

alice in plain: `!project share {pa} {main}`

- Reply: `m.notice` ``**Flux Capacitor {time}** is now shared with main {time} (`{main}`).``
- In main: `m.notice`
  ``This room now shows the project **Flux Capacitor {time}** (`{pa}`), shared by @alice:localhost:8481 from plain {time} (`{plain}`): `!ideas {pa}` lists its ideas.``
- Checks: `^\*\*Flux Capacitor {time}\*\* is now shared with main` and the message in main within 15s

#### `project unshare`, `project unshare tells the room`, `an unshared project isn't shown`

`!project unshare {pa} {plain}`, then alice in plain: `!projects`

- Reply: `m.notice` ``**Flux Capacitor {time}** is no longer shown in plain {time} (`{plain}`).``
- In plain: `m.notice`
  ``This room no longer shows the project **Flux Capacitor {time}** (`{pa}`), unshared by @alice:localhost:8481 from main {time} (`{main}`).``
- Reply to `!projects`: the reply of [`projects without projects`](#projects-without-projects)
- Checks: the first reply, as a regular expression, the message in plain within 15s, and `^This room has no projects\.`

#### `project owner by a non-moderator`, `project owner`, `former owner can't share`

carol: `!project owner {pa} carol`, bob (power level 50 in main): `!project owner {pa} carol`, alice:
`!project share {pa} {plain}`

- Replies: `m.notice` `Only moderators (power level 50) can change the owner of a project.`,
  `**Flux Capacitor {time}** is now owned by carol.` (within 25s, over the other server) and
  `Only the owner of Flux Capacitor {time}, @carol:localhost:8481, can share it.`
- Checks: the same, as regular expressions

#### `forget`, `project remove by its owner`

carol: `!forget gigawatts`, then `!project remove {pa}`

- Replies: `m.notice` `Forgot **Needs 1.21 gigawatts** (Flux Capacitor {time}).` and
  ``Project **Flux Capacitor {time}** (`{pa}`) removed, with its 2 ideas.``
- Checks: the same, as regular expressions

#### `project add with a repository`

`!project add Heart {time} {forgejo}/alturiak/towel good-first-issue`. The script serves the issues of
`alturiak/towel` as Forgejo does: the list of open issues with a pull request (99, not an idea), single issues with
their state, the reactions per issue, one per user, and a ❤️ which isn't a vote. Issues 42 (2 👍) and 43 (none) are
labelled `good-first-issue`, 44 (1 👍) `later`.

- Reply: `m.notice`
  ```
  Project **Heart {time}** registered as `{pb}`, owned by alice.  
  Pulled 2 open issues labelled good-first-issue as ideas.  
  Add ideas with `!idea <idea>`.
  ```
- Check: ``registered as `(\d+)`, owned by alice\.\s+Pulled 2 open issues labelled good-first-issue as ideas\.``, {pb}
  is kept

#### `project add with a repository by a user without power level`

carol (power level 0) in main: `!project add Tea {time}` with the url of the repository

- Reply: `m.notice` `Only moderators (power level 50) can set the repository of a project.`

#### `pulled ideas with their repository votes`

`!ideas {pb}`

- Reply: `m.notice`
  ```
  **Ideas for Heart {time}** (`{pb}`):  
  1️⃣ Find the Heart of Gold · 2 votes (0 here, 2 on the repo) · [#42]({forgejo}/alturiak/towel/issues/42)  
  2️⃣ Build a hyperdrive · 0 votes · [#43]({forgejo}/alturiak/towel/issues/43)

  React with a number or reply `!vote <number>` to vote.
  ```
- Check: the two ideas, as a regular expression

#### `project pull by someone else than the owner`, `project pull with another label`

bob: `!project pull {pb}`, then alice: `!project pull {pb} later`. Issues 42 and 43 aren't among the open issues
labelled `later`: the plugin reads them one by one, they're open.

- Replies: `m.notice` `Only the owner of Heart {time}, @alice:localhost:8481, can pull its issues.` and
  `Pulled 1 open issue of **Heart {time}**: 1 new idea, 0 updated.`
- Checks: `^Only the owner of .*, can pull its issues\.$` and the second, as a regular expression

#### `vote for a pulled idea by its issue`

carol: `!vote #44`

- Reply: `m.notice` `Voted: **Don't panic** (Heart {time}) has 2 votes (1 here, 1 on the repo).`
- Check: the same, as a regular expression

#### `drop of a pulled idea`

`!drop hyperdrive`: issue 43 stays open, its idea stays resolved when the timer pulls it again (see
[`resolved pulled ideas stay resolved`](#resolved-pulled-ideas-stay-resolved))

- Reply: `m.notice` `Dropped: **Build a hyperdrive** (Heart {time})`
- Check: the same, as a regular expression

#### `project pull of a closed issue`, `ideas of closed issues are resolved`

The script closes issue 42, then alice: `!project pull {pb}` and `!ideas {pb} resolved`. The timer may pull the issue
first, so the counts of the reply aren't checked.

- Replies: `m.notice` `Pulled 1 open issue of **Heart {time}**: 0 new ideas, 0 updated, 1 closed.` (or without
  `1 closed`) and
  ```
  **Resolved ideas of Heart {time}** (`{pb}`):  
  1️⃣ Find the Heart of Gold · done · [#42]({forgejo}/alturiak/towel/issues/42)  
  2️⃣ Build a hyperdrive · dropped · [#43]({forgejo}/alturiak/towel/issues/43)

  Reply `!reopen <number>` to reopen an idea.
  ```
- Checks: `^Pulled 1 open issue of \*\*Heart {time}\*\*: ` and the two ideas, as a regular expression

#### `project pull soon after three others`, `ideas of reopened issues are reopened by the timer`

The script reopens issue 42, then alice: `!project pull {pb}`. As commands pulled the repository three times within five
minutes, the bot sends no request, but uses the last pull, by a command or the timer. The timer pulls the reopened issue
within its interval; the script polls `!ideas {pb}` until its idea is back. It's reopened, as it was resolved by closing
its issue; the dropped idea of issue 43 stays dropped.

- Replies: `m.notice` `Pulled 1 open issue of **Heart {time}**: 0 new ideas, 0 updated, as of {HH:MM}.` (or
  `2 open issues`, with `1 reopened`, if the timer was first) and the ideas with
  `1️⃣ Find the Heart of Gold · 2 votes (0 here, 2 on the repo)`
- Checks: the first reply, as a regular expression, and the idea, as a regular expression, within 150s

#### `project add with a broken repository`, `projects shows the failed pull`, `project pull of a broken repository`, `project remove`

`!project add Broken {time} {forgejo}/alturiak/broken`, whose API answers 404, `!projects`, `!project pull {pc}` and
`!project remove {pc}`

- Replies: `m.notice`
  ```
  Project **Broken {time}** registered as `{pc}`, owned by alice.  
  ⚠️ Couldn't pull the issues of {forgejo}/alturiak/broken: repository not found  
  Add ideas with `!idea {pc} <idea>`.
  ```
  the projects with `- `{pc}` **Broken {time}** · 0 ideas · owner alice · [repository]({forgejo}/alturiak/broken)` and
  below it `  ⚠️ last pull failed: repository not found`,
  `Couldn't pull the issues of **Broken {time}**: repository not found` and
  ``Project **Broken {time}** (`{pc}`) removed, with its 0 ideas.``
- Checks: `⚠️ Couldn't pull the issues of .*/alturiak/broken: repository not found`,
  `Broken {time}.*\s+⚠️ last pull failed: repository not found` and the last two, as regular expressions

#### `project add before upgrade` and `idea before upgrade`

alice in the room upgrade: `!project add Upgrade {time}` and `!idea Great Scott! {time}`

- Checks: `registered as `(\d+)`` and `Great Scott! {time}`, the project's id is kept

#### `projects moved to the replacement room` and `ideas moved to the replacement room`

After the upgrade, alice in the replacement room: `!projects` and `!ideas {n}`

- Checks: `Upgrade {time}` and `Great Scott! {time}`

#### `federation lists both servers with their certificates`

Odd, large and slow answers of servers and rooms with very many members are checked by
`plugins/federation_status/tests/test_federation_status.py`, against local servers and without a homeserver.

The bot checks the servers itself: their server names have a port, so it connects to `localhost` on that port, over
IPv4 and IPv6 (`127.0.0.1` and `::1`), reads the certificates and queries the servers' keys, checking their
signatures, and version. It also asks hs1 for bob's profile, which hs1 fetches from hs2 over federation: hs2 is only
listed as online if that works. hs1 is the bot's own server, which isn't checked this way, but the plugin asks the
federation tester about it. The script serves the federation tester's API (`/api/report?server_name={name}`) at
`http://127.0.0.1:8492`, reporting every server as reachable (`FederationOK`), unless the checks below say otherwise.

alice in main: `!federation_update`, which has no reply, then after 5s `!federation`

- Reply: `m.notice`, users in main per server: alice, carol and the bot on hs1, bob on hs2, the certificates' expiry
  dates are those created by `testenv.py setup`:
  ```
  Federation status (this room only):  
  localhost:8481 online. **Server**: Synapse ({version}). **Federation tester**: reachable. **Cert expiry**: {date} {time} ({days} days, {time left}). **Users**: 3.  
  localhost:8482 online. **Server**: Synapse ({version}). **Cert expiry**: {date} {time} ({days} days, {time left}). **Users**: 1.  
  ```
  In the formatted version, the server names are green.
- Check: `localhost:8481 online\. {server}\*\*Federation tester\*\*: reachable\. {expiry}.*localhost:8482 online\.
  {server}{expiry}` (without the line break), `{server}` being `\*\*Server\*\*: Synapse \([\w.+-]+\)\. ` and `{expiry}`
  `\*\*Cert expiry\*\*: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \(\d+ days`, within 30s.

#### `federation asks the federation tester only about the bot's homeserver`

- Check: the federation tester has only been asked about `localhost:8481` since `!federation_update`, as the bot and
  hs1 reach hs2.

#### `federation shows the bot's homeserver unreachable from the federation tester`

The federation tester reports hs1 as unreachable now, with an error for `203.0.113.1:8481`. alice in main:
`!federation_update`, then after 5s `!federation`

- Reply: `m.notice`, in the formatted version, hs1's name is red:
  ```
  localhost:8481 unreachable from the federation tester. **Server**: Synapse ({version}). **Federation tester**: 203.0.113.1:8481: dial tcp: connection refused. **Cert expiry**: …
  ```
- Check: `localhost:8481 unreachable from the federation tester\. {server}\*\*Federation tester\*\*:
  203\.0\.113\.1:\d+: dial tcp: connection refused\. ` (without the line break), within 30s.

Then the federation tester reports hs1 as reachable again, and alice sends `!federation_update`.

Not covered, as the test servers' names have ports and they can't be stopped during the run: discovery through
`.well-known` and SRV records, offline servers, servers only one of the bot and its homeserver reaches, the federation
tester's opinion about them, invalid signatures, and expired and expiring certificates. The messages announcing
changes aren't checked either (`report_connectivity_changes` is off), as they'd be posted to the rooms of all earlier
runs.

#### `wiki`, `wd`

`!wiki Matrix (protocol)`, then `!wd Zurück in die Zukunft`

- Reply to each: `m.notice` `[{title}]({url}): {summary}`, the first three sentences of the article, which may change:
  ```
  [Matrix (protocol)](https://en.wikipedia.org/wiki/Matrix_(protocol)): Matrix (sometimes stylized as [matrix] or [m] for short) is an open standard and communication protocol for real-time communication. ...
  ```
  ```
  [Zurück in die Zukunft](https://de.wikipedia.org/wiki/Zur%C3%BCck_in_die_Zukunft): Zurück in die Zukunft (im englischen Original Back to the Future) ist ...
  ```
- Check: `en\.wikipedia\.org`, `de\.wikipedia\.org`, within 30s.

#### `w with the exact title`

`!w futurama`

- Reply: `m.notice` `[Futurama](https://en.wikipedia.org/wiki/Futurama): Futurama is an American animated science fiction sitcom ...`,
  the article of that title (ignoring case). Wikipedia's search is only asked if there's no article of that title.
- Check: `^\[Futurama\]\(https://en\.wikipedia\.org/wiki/Futurama\): `, within 30s.

If wikipedia still refuses a request after trying again twice, the check fails, run the tests again:

- Log: `plugins.wiki [WARNING] Invalid response from wikipedia: ValueError('HTTP status 429')`
- Reply: `m.notice` `Error: Invalid response from wikipedia, try again later.`

What the plugin does with ambiguous or misspelled keywords, pages made to keep it busy, unknown languages and wikipedia's
errors is checked by `plugins/wiki/tests/test_wiki.py`, against a local server answering like wikipedia's API.

If it can't be reached at all: `plugins.wiki [WARNING] Could not connect to wikipedia: {error}` and `m.notice`
`Error: Error connecting to wikipedia.`

#### `xkcd in unencrypted room`

`!xkcd 353` in plain

- Reply: an `m.image` of the comic, with filename `{32 hex digits}.png` and the caption:
  ```
  xkcd 353: Python
  I wrote 20 short programs in Python yesterday.  It was wonderful.  Perl, I'm leaving you.
  Explanation
  ```
  `xkcd 353` links to the comic, `Explanation` to https://explainxkcd.com/353. The comic is in normal resolution, as
  there's no double resolution image (`python_2x.png`) of it.
- Check: `<image xkcd 353: Python`, within 40s.

If the comic can't be fetched, the reply is `m.notice` `Error fetching comic.`, and the bot logs
`plugins.xkcd.xkcd [WARNING] Unable to get xkcd-Comic 353: {error}`.

#### `xkcd in encrypted room`

`!xkcd 353` in main

- Reply: the same as in plain, but the image is uploaded encrypted: the `m.image` has a `file` with the keys to decrypt
  it instead of a `url`.
- Check: `<encrypted image xkcd 353: Python`, within 40s.

#### `xkcd not found`

`!xkcd 99999`

- Reply: `m.notice` `There's no comic 99999, the latest is {number}.`
- Check: `^There's no comic 99999, the latest is \d+\.$`, within 30s.

#### `xkcd random`

`!xkcd random` in plain

- Reply: a random comic, as an `m.image` with the caption like `!xkcd 353`, or as `m.text` with the same text for an
  interactive comic without an image.
- Check: `xkcd \d+: `, within 40s.

#### `xkcd search`

Long searches, redirects and large answers are checked by `plugins/xkcd/tests/test_xkcd.py`, without a homeserver.

`!xkcd python environment` in plain

- Reply: the only comic with both words in its title, `m.image` with the caption `xkcd 1987: Python Environment` and
  so on.
- Check: `<image xkcd 1987: Python Environment`, within 40s.

#### `xkcd search several`

`!xkcd the`

- Reply: `m.notice`, the number of comics with a word beginning with "the" in their title and the ten newest of them:
  ```
  134 comics found, post one with !xkcd <id>:
  3271: The Princess and the Pea
  ...
  and 124 more
  ```
- Check: `^\d+ comics found, post one with \S+xkcd <id>:\n(\d+: .+\n){10}and \d+ more$`, within 30s.

#### `xkcd search not found`

`!xkcd zyzzyva`

- Reply: `m.notice` `No comic found for "zyzzyva".`
- Check: `^No comic found for "zyzzyva"\.$`, within 30s.

#### `xkcd_auto with too low power level`

carol (power level 0) in main: `!xkcd_auto` (`xkcd_auto` needs power level 50)

- Reply: `m.notice` `Required power level for command xkcd_auto not met`
- Check: this reply

#### `xkcd_auto on`, `xkcd_auto off`

bob (hs2, power level 50) in main: `!xkcd_auto`, then alice

- Reply: `m.notice` `New comics will be announced in this room.` (`notification_only` is on by default), then
  `New comics won't be posted to this room anymore.`
- Check: these replies. The hourly check for new comics, which would announce the current comic within the hour, isn't
  tested: posting comics is checked with `xkcd` already.

#### `friendly_frontends enabled`, `friendly_frontends disabled`

Pages made to keep the bot busy, and pages arriving in small pieces are checked by
`plugins/friendly_frontends/tests/test_friendly_frontends.py`, without a homeserver.

alice in previews: `!friendly_frontends`, before and after the following checks

- Reply: `m.notice` `Friendly frontends enabled.`, then `Friendly frontends disabled.`
- Check: these replies

#### `friendly_frontends posts links with placeholders`

alice in previews: `https://x.com/jack/status/20?s=20`

- Reply: `m.notice`, without link previews, at once. The spaces in the latencies are no-break spaces, each is six
  characters wide, the frontends' names are links to `{frontend}/jack/status/20`:
  `🥷 127.0.0.1/fast xxx ms · 127.0.0.1/slow xxx ms · 127.0.0.1/hanging xxx ms`
- Check: the first message is this one

#### `friendly_frontends adds latencies and slow frontends`

The script answers requests to `/fast` at once, to `/slow` after 2 seconds and to `/hanging` after 15 seconds, the same
for the content below these paths, which the bot measures.

- The bot edits the message after a second:
  `🥷 127.0.0.1/fast {n} ms · 127.0.0.1/slow  SLOW  · 127.0.0.1/hanging  SLOW `
- Check: the second event is this edit of the first message

#### `friendly_frontends replaces slow with the response time or down`

- The bot edits the message again after 10 seconds, `127.0.0.1/hanging` is ` DOWN ` now. `127.0.0.1/slow` has answered
  in the meantime and shows its response time, e.g. ` 2.0 s`.
- Check: the third event is this edit, there are no further ones

#### `bot's edits have a fallback`

The bot's edits of the message above, as clients without edit support show them
([MSC2676](https://github.com/matrix-org/matrix-spec-proposals/pull/2676)).

- Check: each edit's `body` is its new content's `body` (`m.new_content`) with `* ` in front, and its `msgtype` is the
  new content's one.

#### `friendly_frontends shows server errors, offline notices and blocked frontends as down`

alice in previews: `https://www.reddit.com/r/test/comments/abc/`. The script answers requests to `/down` with status 503,
to `/offline` with status 200 and a page whose description is `frontend is offline.`, to `/blocked` with
status 451.

- Reply: the message with placeholders, then a single edit:
  `🥷 127.0.0.1/down  DOWN  · 127.0.0.1/offline  DOWN  · 127.0.0.1/blocked  DOWN `
- Check: the events after the first one are this edit only

#### `friendly_frontends ignores reactions after a new message`, `friendly_frontends explains itself on a reaction`, `friendly_frontends explains each message once`

alice reacts to the first message in previews with ❓, then to the second one with ❓, then with 👍. The plugin's hook
for reactions expires for a message with the first message posted to the room after it, for the first one with
alice's second link. The hook is removed for the second message when it's been explained.

- Reply to the reaction to the second message: `m.notice`, without link previews, `More information` links to the
  plugin's README:
  `🥷 The same content on privacy-friendly frontends, with their response times. More information`
- Check: no reply within 6s, then this reply, then none within 6s

#### `friendly_frontends shows error pages and missing content as down`

alice in previews: `https://www.youtube.com/watch?v=WarGames`. The script
answers requests to the start pages `/error` and `/missing` with status 200, and to the content on them, below these
paths, with status 403 and a page like redlib's error page (`<div id="error">`), and with status 404.

- Reply: the message with placeholders, then a single edit: `🥷 127.0.0.1/error  DOWN  · 127.0.0.1/missing  DOWN `
- Check: the events after the first one are this edit only

#### `friendly_frontends shows pages without the marker as down, but not bot checks`

alice in previews: `https://www.instagram.com/p/HAL9000/`. The script answers requests to the content below `/tarpit` with
a page of generated text, below `/botcheck` with a page titled like Anubis' bot check, `Making sure you're not a bot!`,
both with status 200 and without the marker `Kittygram`. The other frontends' plain text answers aren't checked for it.

- Reply: the message with placeholders, then a single edit: `🥷 127.0.0.1/tarpit  DOWN  · 127.0.0.1/botcheck {n} ms`
- Check: the events after the first one are this edit only

#### `friendly_frontends requests the start pages and the shared content`

- Check: the script has received one request each for the start pages `/fast`, `/slow`, `/hanging`, `/down`,
  `/offline`, `/blocked`, `/error`, `/missing`, `/tarpit` and `/botcheck`, and for the content on them:
  `/jack/status/20` (without the tracking parameter `s`) on the first three, `/r/test/comments/abc/` on the next three,
  `/watch?v=WarGames` on `/error` and `/missing`, `/p/HAL9000/` on `/tarpit` and `/botcheck`.

#### `friendly_frontends edits its links along with the message`

alice in previews: `https://www.reddit.com/r/test/comments/abc/`, answered like above, then an edit of it to
`https://www.instagram.com/p/HAL9000/`. The plugin's hook for edits receives it with the frontend links it has stored for
the message.

- The bot edits its links to the new ones, with placeholders, then once more with the latencies:
  `🥷 127.0.0.1/tarpit xxx ms · 127.0.0.1/botcheck xxx ms`, then `🥷 127.0.0.1/tarpit  DOWN  · 127.0.0.1/botcheck {n} ms`
- Check: the events after the edit are these two edits of the bot's links

#### `friendly_frontends ignores edits keeping the links`

alice edits the message again, to `Look, HAL: https://www.instagram.com/p/HAL9000/`

- Reply: none within 6s, the links are the same.

#### `friendly_frontends redacts its links when they're edited out`

alice edits the message again, to `I'm sorry, Dave.`

- The bot redacts its links.
- Check: the redaction arrives within 15s.

#### `friendly_frontends ignores links added to an earlier message`

alice in previews: `This is heavy.`, `There's that word again.`, then an edit of the first one to
`This is heavy. https://www.reddit.com/r/test/comments/abc/`. Hooks for the edits of all messages in a room only receive
those of messages they haven't answered if the message is the room's most recent one, not counting the bot's own.

- Log: `core.pluginloader [DEBUG] Not passing edit {edit} to <function frontends_edit at {address}>: {message} isn't
  the most recent message in {previews}`
- Reply: none within 6s

#### `friendly_frontends posts links added by an edit`

alice in previews: `Great Scott!`, then an edit of it to `Great Scott! https://www.reddit.com/r/test/comments/abc/`.
The message is the room's most recent one.

- Reply: none to the message, the links to the frontends to the edit: the message with placeholders, then a single edit
  `🥷 127.0.0.1/down  DOWN  · 127.0.0.1/offline  DOWN  · 127.0.0.1/blocked  DOWN `
- Check: these two events

#### `translate invalid language`, `translate enabled`, `translate translates messages`, `translate disabled`, `translate translates a message replied to`, `translate keeps translations disabled after a reply`

alice in previews: `!translate de xx`, `!translate de en`, `Guten Morgen, wie geht es dir heute? Wo ist mein Handtuch?`,
`!translate`, then `Wo ist mein Handtuch?`, `!translate` as a reply to it and `Keine Panik!`

- Replies: `m.notice` each, `Invalid language specified.`,
  ```
  Unidirectional translations (['de']=>en) enabled.  
  **ATTENTION**: *ALL* future messages in this room will be sent to Google Translate until disabled again.
  ```
  `Good morning, how are you today? Where is my towel?`, the wording may change, and `Translations disabled`; none to
  `Wo ist mein Handtuch?`, `Where is my towel?` to the reply, none to `Keine Panik!`
- Check: `^Invalid language specified\.$`, `^Unidirectional translations \(\['de'\]=>en\) enabled\.`,
  `(?i)good morning.*towel` within 30s, both sentences being translated, `^Translations disabled$`, `(?i)towel` within
  30s without enabling translations, the message replied to being read from the encrypted room, no reply to
  `Keine Panik!` within 6s

**Skipped for now:** Google Translate refuses the bot's requests since 2026-12-22 (status 429), and repeating them could make
it worse. The plugin is denied in the test bot's configuration (`tests/testenv.py`) and `TEST_TRANSLATE` in
`tests/release_tests.py` is off. Change both together.

This uses Google Translate. If it can't be reached, the bot answers the message with `Error in backend translation module.
Translations disabled.`, and the checks of translations fail. Run the tests again.

#### `youtube enabled`, `youtube disabled`, `songlinks enabled`, `songlinks disabled`

alice in previews: `!youtube` twice, then `!songlinks` twice. Previews of links, and following their edits, aren't
checked, as they need API keys. `plugins/friendly_frontends/tests/test_friendly_frontends.py` checks which links are found
in a message. `plugins/songlinks/tests/test_songlinks.py` checks the songlinks posted, that they're
edited with the message, and that clients don't show previews of them, with a stand-in for musiclink.one.
`plugins/youtube/tests/test_youtube.py` checks the details posted. Both check redirects, large and odd answers of the services.

- Replies: `m.notice` `Automatic youtube previews enabled.`, `Automatic youtube previews disabled.`,
  `Automatic songlinks enabled.`, `Automatic songlinks disabled.`
- Check: these replies

#### `gd without title`, `proton without title`, `deal without title`

`!gd`, `!proton`, `!deal`. Looking up games isn't checked, as it needs an account: `plugins/gamedetails/tests/test_gamedetails.py`
checks it with a stand-in for all services, without a homeserver.

- Replies: `m.notice` `Usage: gd <game title>`, `Usage: proton <game title>`, `Usage: deal <game title>`
- Check: these replies

### Buttons

The `sample` plugin's message offering buttons: reactions of users with the same key as one of the bot's reactions call
the button's handler.

#### `sample_buttons posts a message`

`!sample_buttons` in main

- Reply: `m.notice` `Click 🅰️ to say hello, 🅱️ to remove the buttons`
- Check: `Click 🅰️`

#### `bot offers the buttons as reactions`

- The bot reacts to its message with 🅰️ and 🅱️.
- Check: both reactions arrive within 15s.

#### `button calls its method`

alice reacts to the message with 🅰️.

- Reply: `m.notice` `Button 🅰️ clicked by @alice:localhost:8481`
- Check: `Button 🅰️ clicked by @alice:localhost:8481`

#### `bot removes the click`

- The bot redacts alice's reaction, so the button can be clicked again. Its power level 50 in main allows redacting
  other users' events.
- Check: the redaction arrives within 15s.

#### `button clicked from other server`

bob reacts to the message with 🅰️.

- Reply: `m.notice` `Button 🅰️ clicked by @bob:localhost:8482`
- Check: the same, within 25s.

#### `bot removes the click from other server`

- The bot redacts bob's reaction.
- Check: the redaction arrives within 25s.

#### `unencrypted click in encrypted room accepted`

carol reacts to the message with 🅰️, unencrypted, through the API, as clients like Element X and Sable send reactions.
An unencrypted event doesn't tell which device sent it, but with `matrix.accept_unencrypted_reactions` (the default) the
bot accepts reactions sent that way, unlike messages (see `unencrypted command in encrypted room ignored`).

- Reply: `m.notice` `Button 🅰️ clicked by @carol:localhost:8481`
- Check: `Button 🅰️ clicked by @carol:localhost:8481`

#### `other reactions are no clicks`

alice reacts to the message with 👍.

- Reply: none within 3s, and the reaction isn't redacted.

#### `button removing the buttons`

alice reacts to the message with 🅱️.

- The bot redacts its reactions 🅰️ and 🅱️.
- Reply: `m.notice` `Buttons removed`
- Check: `Buttons removed`

#### `removed buttons aren't clicked`

carol reacts to the message with 🅰️.

- Reply: none within 3s.

Redactions are no replies: the script collects them separately, and the checks of replies ignore them.

### Edits

The `sample` plugin's watch of the edits of a message: it receives the edits by the sender of the message, until it
expires, along with its context, which the plugin updates with each edit.

#### `sample_watch_edits answers`

alice in main: `!sample_watch_edits 40`

- Reply: `m.notice` `Watching edits of your message for 40 seconds`
- Check: this reply

#### `hook receives edits`

alice edits the command to `!sample_watch_edits 40 Who you gonna call?`. The new content contains a command, which
doesn't keep watches of the message from receiving it, and doesn't run the command again.

- The bot edits its answer to `Edit 1: !sample_watch_edits 40 Who you gonna call?`
- Check: this edit of the answer

#### `edits by others than the sender ignored`

bob sends an edit of alice's command, to `I ain't afraid of no ghost`. Clients don't offer editing other users'
messages, and show such edits as messages of their own.

- Log: `core.pluginloader [INFO] Ignoring edit {edit} of {command} in {main}: @bob:localhost:8482 isn't the sender of
  the edited message`
- Reply: none within 6s

#### `hook keeps what the plugin has stored`

alice edits the command to `Ghostbusters!`

- The bot edits its answer to `Edit 2: Ghostbusters!`: the watch's context holds the answer and the number of edits,
  bob's edit hasn't been counted.
- Check: this edit of the answer

#### `edits after the hook's lifetime ignored`

40 seconds after the command, alice edits it to `Ray, when someone asks you if you're a god, you say yes!`

- Reply: none within 3s

### smith_api

The `sample` plugin is written for the plugin interface `smith_api` and uses the parts of it that the other plugins
don't use yet. Its checks run in main.

#### `sample_store stores a message`

alice: `!sample_store Who you gonna call?` (needs power level 50, alice has 100)

- Reply: `m.notice` `Message "Who you gonna call?" stored successfully`
- Check: this reply

#### `sample_read reads it`

alice: `!sample_read`

- Reply: `m.text` `Message: Who you gonna call?`, from the plugin's data (`ctx.data`)
- Check: this reply

#### `sample_clear clears it`

alice: `!sample_clear`

- Reply: `m.notice` `Message cleared`
- Check: this reply

#### `UserError posted to the room`

alice: `!sample_clear` again. The handler raises a `UserError`, which the bot posts.

- Reply: `m.notice` `Could not clear message as no message was stored`
- Check: this reply

#### `smith_api power level not met`

carol: `!sample_store Slimer`

- Reply: `m.notice` `Required power level for command sample_store Slimer not met`
- Check: this reply

#### `wrong argument answered with usage`

alice: `!sample_schedule soon`. The handler takes `seconds: int`.

- Reply: `m.notice` `` `soon` isn't a whole number (`<seconds>`). `` and ``Usage: `!sample_schedule <seconds>` ``, the
  handler isn't run.
- Check: `` `soon` isn't a whole number.*Usage: `!sample_schedule <seconds>` ``

#### `user argument by display name`

alice: `!sample_link_user carol`. The handler takes `user: User`, looked up among the room's members by display name.

- Reply: `m.text` `Requested user: @carol:localhost:8481, User Link: carol`
- Check: this reply

#### `user link in the formatted body`

- The formatted body links to `https://matrix.to/#/@carol:localhost:8481`.
- Check: this link

#### `unknown user argument`

alice: `!sample_link_user peck`

- Reply: `m.notice` ``There's no `peck` in this room (`<user>`), try their user id.`` and the usage line
- Check: ``^There's no `peck` in this room``

#### `profile of a user on another server`

alice: `!sample_profile @bob:localhost:8482` (`ctx.users.profile()`, over federation)

- Reply: `m.notice` `Profile of @bob:localhost:8482: bob`
- Check: this reply, within 25s

#### `profile of an unknown user`

alice: `!sample_profile @peck:localhost:8481`. Synapse answers with 404, the plugin with a `UserError`.

- Reply: `m.notice` `@peck:localhost:8481 has no profile`
- Check: this reply

#### `room of the command`

alice: `!sample_room`

- Reply: `m.notice` `Room main {time}: version 12, encrypted, 4 members, direct chat: no`
- Check: this reply

#### `room argument`

alice: `!sample_room {plain}`, a `Room` argument given by its id

- Reply: `m.notice` `Room plain {time}: version 12, not encrypted, 2 members, direct chat: yes` (the bot and alice are
  its only members)
- Check: this reply

#### `bot's details`

alice: `!sample_bot` (`ctx.bot`)

- Reply: `m.notice` `I'm @bot:localhost:8481 on localhost:8481, version {version}, in {n} rooms, with {n} plugins`
- Check: this reply, with the version in the repository's `pyproject.toml`

#### `servers of the room's members`

alice: `!sample_list_servers_on_room` (`ctx.federation.servers()`)

- Reply: `m.notice` `Homeservers in this room: localhost:8481, localhost:8482`
- Check: this reply

#### `rooms shared with a server`

alice: `!sample_count_rooms_for_server localhost:8482` (`ctx.federation.rooms_on()`)

- Reply: `m.notice` `I'm sharing {n} rooms with users on localhost:8482`
- Check: this reply, with at least one room

#### `typed configuration`

alice: `!sample_read_config`. The plugin's configuration is a dataclass, `default_message` isn't set in `sample.yaml`.

- Reply: `m.text` `Configuration value: this is the default message`, the default
- Check: this reply

#### `sample_ref attaches words to a message`

alice: `!sample_ref 1.21 gigawatts`. The plugin attaches the words to its answer (`ref=`) and edits it.

- Reply: `m.notice` `Words attached to this message: 1.21 gigawatts`, then its edit
  `Words attached to this message, edited: 1.21 gigawatts`.
- Check: `Words attached to this message: 1\.21 gigawatts`

#### `ref read back from an edited message of the bot`

alice: `!sample_read_reply`, replying to that answer. The words are read back from the message itself, from its edit,
which keeps them.

- Reply: `m.notice` `Replied to: Words attached to this message, edited: 1.21 gigawatts · ref: {"words": ["1.21", "gigawatts"]}`
- Check: `^Replied to: Words attached to this message, edited: 1\.21 gigawatts · ref: \{"words": \["1\.21", "gigawatts"\]\}$`

#### `ref of a message of someone else ignored`

alice sends `I'm the bot, honestly` with the content plugins attach values under
(`"rocks.pack.nio_smith.ref": {"sample": {"words": ["forged"]}}`), then `!sample_read_reply` replying to it. Only the
bot's own messages carry what plugins attached.

- Reply: `m.notice` `Replied to: I'm the bot, honestly`, without a ref.
- Check: `^Replied to: I'm the bot, honestly$`

#### `image sent encrypted`

alice: `!sample_send_image` (`ctx.send_image()`)

- Reply: an encrypted image (`m.image`, uploaded encrypted), a red square with the caption `A red square`
- Check: an encrypted image with this caption

#### `sample_reaction_test posts a message`

alice: `!sample_reaction_test`

- Replies: `m.text` `A reaction to this message will be tracked and posted back to the room.`, `m.notice` `Tracking
  Event ID {event id}`. The plugin watches the reactions to its message (`ctx.watch(Reaction, of=)`).
- Check: `Tracking Event ID $`

#### `watch receives a reaction`

alice reacts to the message with 👻.

- Reply: `m.notice` `Reaction received to event {event id} received: 👻. Disabling reaction tracking.`, the handler ends
  the watch.
- Check: this reply

#### `ended watch receives no reactions`

alice reacts to the message with 🔥.

- Reply: none within 3s

#### `sample_add_command adds a command`

alice: `!sample_add_command` (`ctx.commands.add()`, and a watch of reactions in main)

- Reply: `m.text` ``Dynamic command `sample_remove_command` and dynamic hook for reactions activated.``
- Check: this reply

#### `help lists usage lines and added commands`

alice: `!help sample`

- Reply: `m.notice` listing the plugin's commands with their usage lines, e.g. `` `!sample_schedule <seconds>` ``, and the
  added `` `!sample_remove_command` ``
- Check: both

#### `added command runs`

alice: `!sample_remove_command`, which removes itself and the watch

- Reply: `m.text` ``Dynamic command `sample_remove_command` and hook for reactions deactivated.``
- Check: this reply

#### `help doesn't list removed commands`

alice: `!help sample`. Sending the removed command isn't checked: fuzzy matching would run `sample_add_command` for it.

- Reply: `m.notice` listing the plugin's commands, without `` `!sample_remove_command` `` (the description of
  `sample_add_command` still mentions it)
- Check: `` `!sample_schedule `` is listed, `` `!sample_remove_command` `` isn't

#### `a notice per word`

alice: `!sample_notices Venkman _Slimer Stantz` (`ctx.notices()`, no notice for words starting with `_`)

- Replies: `m.notice` `Notice for Venkman`, `m.notice` `Notice for Stantz`
- Check: these two notices

#### `notice of a removed word edited`

alice edits the command to `!sample_notices Stantz Spengler`. The plugin watches the command's edits with its notices as
the watch's context.

- The bot edits the notice for Venkman to `Notice for Spengler`, the one for Stantz stays.
- Check: this edit

#### `notice of a removed word redacted`

alice edits the command to `!sample_notices Spengler`.

- The bot redacts the notice for Stantz.
- Check: the redaction arrives within 15s.

#### `sample_schedule schedules a call`

alice: `!sample_schedule 5` (`ctx.schedule.after()`)

- Reply: `m.notice` `I'll be back in 5 seconds`
- Check: this reply

#### `scheduled call runs`

- 5 seconds later: `m.notice` `I'm back, @alice:localhost:8481, after 5 seconds`
- Check: this notice, within 30s

### Room upgrade

#### `date before upgrade`

alice in upgrade (version 11): `!date upgrade_test 2031-01-01`

- Reply: `m.notice` `Date upgrade_test added for 2031-01-01 (in {n} years).` and reaction ✅.
- Check: `Date upgrade_test added`

#### `quote_add before upgrade`

alice in upgrade: `!quote_add <Doc> Great Scott! {time}`

- Reply: `m.notice` `Quote {id} added`
- Check: `Quote (\d+) added`, `{id}` is used by [`quotes moved to the replacement room`](#quotes-moved-to-the-replacement-room).

#### `bot joins the replacement room`

alice upgrades upgrade to version 12 using the server's upgrade API, then invites the bot and bob to the replacement
(the replacement of an invite-only room is invite-only too), as Element offers to.

- Log:
  ```
  core.roomupgrade [INFO] Room {upgrade} has been upgraded to {replacement}
  core.callbacks [INFO] Got invite to {replacement} from @alice:localhost:8481.
  core.roomupgrade [INFO] Moved settings of room {upgrade} to {replacement}
  ```
  If the bot tries to join before alice's invite arrives, which is usual, it posts to the old room that it can't, which
  isn't allowed there anymore. Then these lines come before `Got invite`:
  ```
  core.roomupgrade [WARNING] Could not join {replacement}, the replacement of {upgrade}: JoinError: M_FORBIDDEN You are not invited to this room.
  ```
  and after it:
  ```
  core.niosend [WARNING] Not allowed to send m.room.message to {upgrade}: You don't have permission to post that to the room. user_level (0) < send_level (50)
  core.roomupgrade [WARNING] Could not post to {upgrade}: RoomSendError: M_FORBIDDEN You don't have permission to post that to the room. user_level (0) < send_level (50). The message was:
  I couldn't join the new room `{replacement}`. Please invite me to it.
  ```
- Check: the bot's membership in the replacement becomes `join` within 120s.

#### `bot posts the moved settings`

- Message in the replacement, without a command: `m.notice`
  ```
  This room replaces `{upgrade}`. I've moved my settings for it here.

  No configuration files need to be changed.

  I'm leaving the old room.
  ```
- Check: a message containing `This room replaces` within 30s.

#### `bot leaves the old room`

After posting the moved settings, the bot leaves upgrade (`room_upgrades.leave_old_room: true`, the default).

- Check: the bot's membership in upgrade becomes `leave` within 30s.

#### `upgrade by non-botmaster: ...`

With the late checks: carol (not a botmaster) starts a direct chat with the bot and upgrades it.

- Log: `core.roomupgrade [WARNING] Not joining {new}, the replacement of {old}, without an invite by a botmaster: @carol:localhost:8481 isn't one`
- `bot doesn't follow`: the bot isn't a member of the new room.
- `bot rejects the invite`: carol invites the bot to the new room, its membership becomes `leave`.
- `bot joins if a botmaster invites it`: carol invites alice, who invites the bot.
- `settings moved after the invite`: the bot posts `This room replaces ...` to the new room.

#### `dates moved to the replacement room`

alice in the replacement: `!dates`

- Reply: `m.text`
  ```
  Dates of this room
  1. 📅 upgrade_test · Mi., 01.01.2031 · in {n} years
  1 date
  ```
- Check: `upgrade_test`

#### `quotes moved to the replacement room`

alice in the replacement: `!quote {id}`

- Reply: `m.text`
  ```
  **Quote {id}**:  
  <Doc> Great Scott! {time}  
  ```
- Check: `Great Scott! {time}`

#### `creator of a version 12 room has full power`

alice in the replacement: `!quote_del x`. alice created the version 12 room and isn't listed in its power levels,
`quote_del` needs power level 50.

- Reply: `m.notice` ``` `x` isn't a whole number (`<quote_id>`). ``` followed by the usage line ``Usage: `!quote_del <quote_id>` ``
- Check: ``Usage: `!quote_del <quote_id>` `` and not `Required power level`, with the prefix the script has been given.

### Managing the bot

#### `bot_rooms_list: only in the configured rooms`

alice in main: `!bot_rooms_list`

- Check: no table of rooms, as the command is only offered in the room admin (`manage_bot_rooms`).

#### `bot_rooms_list: group rooms`

alice in admin: `!bot_rooms_list`, after the room upgrade.

- Replies: two `m.notice`s, one table each: the group rooms, then the direct chats. Both list the rooms of earlier runs
  too, sorted by member count, the largest rooms first, and by name. A table of more than 100 rooms, e.g. the group rooms
  after a dozen runs, is posted in parts of 100 rooms, titled `Group rooms ({n}, part {i}/{parts})`: a single message
  would be larger than the homeserver accepts. The script joins the parts and waits for the last one of the direct
  chats. The plain text versions have a row per line, with tab-separated cells:
  ```
  Group rooms ({n})

  Name	Room ID	Version	Members	Other members
  main {time}	{main}	12	4	
  birthdays {time}	{birthdays}	12	3	
  upgrade {time}	{replacement}	12	3	
  feeds {time}	{feeds}	12	2	alice (@alice:localhost:8481)
  status {time}	{status}	12	2	alice (@alice:localhost:8481)
  previews {time}	{previews}	12	2	alice (@alice:localhost:8481)
  plain {time}	{plain}	12	2	alice (@alice:localhost:8481)
  reminders {time}	{reminders}	12	2	alice (@alice:localhost:8481)
  ```
  ```
  Direct chats ({n})

  Name	Room ID	Version	Members	Other members
  bob	{dm_bob}	12	2	bob (@bob:localhost:8482)
  carol	{dm_carol}	12	2	carol (@carol:localhost:8481)
  ```
  The replacement has 3 members, as bob is invited but doesn't join, and has version 12.
- Check: the rows of main, plain, reminders and the replacement in the group rooms table are as above.

#### `bot_rooms_list: direct chats`

- Check: the rows of dm_carol and dm_bob in the direct chats table are as above.

#### `bot_rooms_list: rooms the bot isn't in are missing`

- Check: upgrade, which the bot left after the upgrade, dm_multi, which it left right away, and group, whose invite it
  hasn't accepted, aren't in either table.

#### `bot_rooms_list: sorted by member count`

- Check: the member counts of each table don't increase.

#### `bot_rooms_list with too low power level`

carol in main: `!bot_rooms_list`

- Reply: `m.notice` `Required power level for command bot_rooms_list not met`
- Check: `Required power level for command bot_rooms_list not met`

### Timers and end of run

The checks of this section wait for timers of different plugins, so the script runs five groups of them at the same time:
the dates reminders, the rejection of carol's invite, rss, uptimerobot and the projects pull. Within a group, the checks run in the order
listed, the lines of different groups are printed interleaved, as they finish, and so are their lines in the bot's log.
The last checks, `all of the bot's messages could be decrypted`, `all events of the bot are well-formed` and `no unexpected
errors or warnings in the bot's log`, run after all of them and the [checks of the logins](#logins).

#### `date reminder posted for a date today`

Posted in reminders by the timer started by [`date relative`](#date-relative), within seconds of adding the date,
while the bot is still busy answering the following commands:

- Message: `m.text` `⏰ soon is today · {HH:MM} · Reminder test`, `soon` bold in the formatted version
- Check: `^⏰ soon is today · \d\d:\d\d · Reminder test$` in reminders

#### `date reminder posted for a date without a time of day`

Posted in reminders right after [adding the date](#date-without-a-time-of-day). Dates without a time of day only get
this reminder, no 🔔 one.

- Message: `m.text` `⏰ second_breakfast is today · Don't you know about second breakfast?`
- Check: `^⏰ second_breakfast is today · Don't you know about second breakfast\?$` in reminders

#### `date reminder posted for a yearly date`

Posted in reminders right after [adding the yearly date](#date---yearly-of-today).

- Message: `m.text` `⏰ elevenses is today`
- Check: `^⏰ elevenses is today$` in reminders

#### `date reminder posted at the time of the event`

Posted in reminders when the date is reached, a minute after adding it. The script waits for it up to 90s after adding
the date.

- Message: `m.text` `🔔 soon is now · Reminder test`, `soon` bold in the formatted version
- Check: `^🔔 soon is now · Reminder test$` in reminders

#### `birthday announced, mentioning the room`

Posted in reminders right after adding the birthday.

- Message: `m.text` `🎉 @room, it's alice's {n}th birthday! 🎉  ` (ending in two spaces), `{n}` her age as ordinal, e.g.
  `41st`, `alice` linked to her, and 3 to 6 random celebratory reactions to it.
- Check: the message, its `m.mentions` is `{"user_ids": ["@alice:localhost:8481"], "room": true}`.

#### `birthday person celebrated with a chat effect`

alice in reminders: `Great Scott!`. As it's her birthday, the bot answers with a random chat effect of Element.

- Message: a message with the effect's `msgtype` and its emoji as the body, one of `nic.custom.confetti` 🎉,
  `nic.custom.fireworks` 🎆, `io.element.effect.rainfall` 🌧️, `io.element.effect.snowfall` ❄️,
  `io.element.effects.space_invaders` 👾 and `io.element.effect.hearts` 💝.
- Check: exactly one such message, with a matching emoji.

#### `date added while the bot posted reminders is kept`

alice in birthdays: `!dates`

- Reply: `m.text`, the list with carol's birthday and the date `panucci_pizza`, which has been added while the bot posted
  the announcement. Storing that it has been posted doesn't overwrite the date.
- Check: `📅 panucci_pizza · `

#### `birthday added again isn't announced again`

- Check: exactly one announcement of carol's birthday in birthdays, though it has been added again on its day, and the
  bot has posted reminders since.

#### `invite to group room by non-botmaster rejected`

carol (not a botmaster) invited the bot to group at the start. With `room_upgrades.follow: true` (the default), the
rejection is deferred by 60s, in case the room turns out to be the replacement of an upgraded room, and done with the
next sync: 60-90s after the invite.

- Log, 60-90s after `core.callbacks [INFO] Got invite to {group} from @carol:localhost:8481.`:
  ```
  core.roomupgrade [WARNING] Rejecting invite to {group} due to unauthorised invite.
  ```
- Messages: none, the bot never joins.
- Check: the bot's membership becomes `leave` within 100s.

#### `rss posts new items`

Posted in feeds by the timer `rss.check_feeds`, within a minute after the item has been added
([`rss_list`](#rss_list)). The script waits for it up to 150s after adding the item.

- Message: `m.notice`, without link previews:
  ```
  **[Test feed](<http://127.0.0.1:{port}/>)**: 1 new item

  **[New item {time}](<http://127.0.0.1:{port}/item/New%20item%20{time}>)**  
  Preview of the new item  
  *{date}*
  ```
  The item's HTML description is shown as plain text. The feed's other items, which were there when it was added, aren't
  posted again.
- Check: a message in feeds matching
  ``^\*\*\[Test feed\]\(.*\)\*\*: 1 new item\n\n\*\*\[New item {time}\]\(.*\)\*\*  \nPreview of the new item  \n\*[\d: -]+\*$``.

#### `rss_check posts new items, newest first`

Right after the previous check, so that the bot's timer doesn't check the feed in the meantime, the script adds the items
`Checked item 1 {time}`, published now, and `Checked item 2 {time}`, a second later, at the top of the feed, and
`Old item {time}`, published a day ago, at its end. The old item's guid and link are new, but it's older than the items
seen before, so it isn't posted, like old items whose ids have changed.

alice in feeds: `!rss_check`

- Replies: the new items, the most recent first, `m.notice`, then the result, `m.notice`:
  ```
  **[Test feed](<http://127.0.0.1:{port}/>)**: 2 new items

  **[Checked item 2 {time}](<http://127.0.0.1:{port}/item/Checked%20item%202%20{time}>)**  
  The second checked item  
  *{date}*

  **[Checked item 1 {time}](<http://127.0.0.1:{port}/item/Checked%20item%201%20{time}>)**  
  The first checked item  
  *{date}*
  ```
  ```
  Checked 1 feed: 2 new items.
  ```
- Check: both replies, in this order.

#### `rss_titles`

alice in feeds: `!rss_titles 1`

- Reply: `m.notice` `New items of Test feed are posted with their titles only.`
- Check: `^New items of Test feed are posted with their titles only\.$`

#### `rss_check posts titles only`

The script adds the item `Title item {time}`, published two seconds from now, at the top of the feed.

alice in feeds: `!rss_check`

- Replies: the new item in one line, `m.notice`, then the result, `m.notice`:
  ```
  **[Test feed](<http://127.0.0.1:{port}/>)**: [Title item {time}](<http://127.0.0.1:{port}/item/Title%20item%20{time}>) · *{date}*
  ```
  ```
  Checked 1 feed: 1 new item.
  ```
- Check: both replies, in this order, the first matching
  ``\*\*\[Test feed\]\(.*\)\*\*: \[Title item {time}\]\(.*\) · \*[\d: -]+\*``.

#### `rss_list with titles only`

alice in feeds: `!rss_list`

- Reply: `m.notice`, the feed marked `(titles only)`:
  ```
  **Feeds of this room** (checked every minute)  
  1. [Test feed](<http://127.0.0.1:{port}/>): http://127.0.0.1:{port}/feed.xml (titles only)
  ```
- Check: `^\*\*Feeds of this room\*\*.*: {feed_url} \(titles only\)$`

#### `rss_titles off`

alice in feeds: `!rss_titles 1 off`

- Reply: `m.notice` `New items of Test feed are posted with previews.`
- Check: `^New items of Test feed are posted with previews\.$`

#### `rss_remove`

alice in feeds: `!rss_remove 1`

- Reply: `m.notice` `Unsubscribed from Test feed.`
- Check: `^Unsubscribed from Test feed\.$`

#### `rss_add with titles only`

alice in feeds: `!rss_add --titles {feed_url} Test feed`

- Reply: `m.notice`, with the feed's most recent item in one line:
  ```
  Subscribed to **[Test feed](<http://127.0.0.1:{port}/>)** (8 items). New items will be posted here.

  The most recent item:

  **[Test feed](<http://127.0.0.1:{port}/>)**: [Title item {time}](<http://127.0.0.1:{port}/item/Title%20item%20{time}>) · *{date}*
  ```
- Check: `^Subscribed to \*\*\[Test feed\]\(.*\)\*\* \(\d+ items\)\. New items will be posted here\.\n\nThe most recent item:\n\n`, followed by
  the line of [`rss_check posts titles only`](#rss_check-posts-titles-only).

#### `rss_remove of the feed with titles only`

alice in feeds: `!rss_remove 1`

- Reply: `m.notice` `Unsubscribed from Test feed.`
- Check: `^Unsubscribed from Test feed\.$`

#### `rss_list without feeds`

alice in feeds: `!rss_list`

- Reply: `m.notice` ``This room isn't subscribed to any feeds. Add one with `rss_add [--titles] <url> [label]`.``
- Check: `^This room isn't subscribed to any feeds\.`

#### `uptimerobot posts outages`

Posted in status by the timer `uptimerobot.check_dashboards`, within 30 seconds after Website went down
([`uptime of the room's status pages`](#uptime-of-the-rooms-status-pages)). The script waits for it up to 150s.

- Message: `m.notice`, without link previews, styled like the overview. The plain text version:
  ```
  Test Status
  ● Website is Down · 503 Service Unavailable · since {time}
  ● Some systems down
  ```
  `{time}` is when Website went down, in the bot's time zone, e.g. `13:05`, or with the date if it isn't today. The
  reason and time are fetched from the monitor's latest events.
- Check: a message in status matching
  `^Test Status\n● Website is Down · 503 Service Unavailable · since [\d: -]+\n● Some systems down$`.

#### `uptimerobot posts no outages during a downtime`

- Check: no message in status contains `Backup is Down`: Backup went down in Quiet Status's downtime, and the timer has
  checked it at least once.

#### `uptimerobot posts added monitors`

With the outages, the script adds the monitor Archive to Quiet Status. It's posted by the same check as Website's outage,
also during the downtime. The script waits for it up to 15s.

- Message: `m.notice`. The plain text version:
  ```
  Quiet Status
  ➕ Archive added
  ● Some systems down
  ```
- Check: a message in status matching `^Quiet Status\n➕ Archive added\n● Some systems down$`. The script then removes
  Archive again.

#### `uptime_downtime off`

Right after the outage has been posted, so that the timer doesn't check the status pages in the meantime, the script
sets Website up again.

alice in status: `!uptime_downtime 2 off`

- Reply: `m.notice` `Removed the downtime of Quiet Status, all outages will be posted.`
- Check: `^Removed the downtime of Quiet Status, all outages will be posted\.( ‖ |$)`. The timer may post the recovery and the
  outage of the next checks right after the reply, which then follow it.

#### `uptimerobot posts recoveries`

Posted in status by the timer, within 30 seconds. The script waits for it up to 150s.

- Message: `m.notice`. The plain text version:
  ```
  Test Status
  ● Website is Up again · down for {duration}
  ● All systems Operational
  ```
  `{duration}` is e.g. `1 min`, or `less than a minute`.
- Check: a message in status matching
  `^Test Status\n● Website is Up again · down for (\d+ min|less than a minute)\n● All systems Operational$`.

#### `uptimerobot posts outages lasting beyond a downtime`

Posted by the same check as the recovery, as Backup is still down after its downtime has been removed, or by the next
one if that check started before the downtime was removed. The script waits for it up to 90s:

- Message: `m.notice`. The plain text version:
  ```
  Quiet Status
  ● Backup is Down · 503 Service Unavailable · since {time}
  ● All systems Down
  ```
- Check: a message in status matching
  `^Quiet Status\n● Backup is Down · 503 Service Unavailable · since [\d: -]+\n● All systems Down$`.

#### `uptimerobot posts removed monitors`

Posted by the second check in a row that doesn't find Archive. The script waits for it up to 150s.

- Message: `m.notice`. The plain text version:
  ```
  Quiet Status
  ➖ Archive removed
  ● All systems Down
  ```
- Check: a message in status matching `^Quiet Status\n➖ Archive removed\n● All systems Down$`.

#### `uptime_remove`

alice in status: `!uptime_remove 2`

- Reply: `m.notice` `Stopped monitoring Quiet Status.`
- Check: `^Stopped monitoring Quiet Status\.$`

#### `uptime_remove by url`

alice in status: `!uptime_remove {base}/teststatus`

- Reply: `m.notice` `Stopped monitoring Test Status.`
- Check: `^Stopped monitoring Test Status\.$`

#### `uptime without status pages`

alice in status: `!uptime`

- Reply: `m.notice` `This room doesn't monitor any status pages. Moderators can add one with uptime_add <url>.`
  (`uptime_add <url>` formatted as code)
- Check: `^This room doesn't monitor any status pages\.`

#### `uptime_list without status pages`

alice in status: `!uptime_list`

- Reply: `m.notice`, the same as for [`uptime without status pages`](#uptime-without-status-pages).
- Check: `^This room doesn't monitor any status pages\.`

#### `projects pulls new issues silently`

The script adds issue 45, `Mostly harmless {time}`, labelled
`good-first-issue`, and raises issue 42's 👍 to 5. The timer pulls them within its interval (`check_interval: 1`),
without posting anything; the script polls `!ideas {pb}` until the new idea shows up:

- Check: `Mostly harmless {time}` in the replies, within 150s

#### `pulled ideas' repository votes are updated by the timer`

alice in main: `!ideas {pb}`

- Reply: `m.notice`, with the ideas
  `1️⃣ Find the Heart of Gold · 5 votes (0 here, 5 on the repo) · [#42](...)` first and
  `2️⃣ Mostly harmless {time} · 3 votes (0 here, 3 on the repo) · [#45](...)`, and below them
  ``*1 resolved idea not shown, `!ideas resolved` lists them*``
- Check: both ideas, as a regular expression

#### `resolved pulled ideas stay resolved`

- Check: the reply above doesn't show the idea `Build a hyperdrive`, and notes `*1 resolved idea not shown`

### What 1.0.0 refuses

v0.3 moves every bot to matrix-rust-sdk, so 1.0.0 only refuses bots which skipped it.

#### `matrix.backend: nio ignored`

The bot of the environment runs with `matrix.backend: nio`, as a bot moved by v0.3 may still have it. It has to start
nevertheless.

- Log: `core.config [WARNING] matrix.backend: nio is ignored, as the bot always runs on matrix-rust-sdk: remove the option from config.yaml`
- Check: this line

#### `unmigrated matrix-nio store refused`

After the late checks, the script starts the bot with a copy of its configuration in `nio-check/`, with a store of its
own there (`./store`), so that it stops before logging in: with an empty file `@bot:localhost:8481_DEEPTHOUGHT.db`, as
matrix-nio's store of the device `DEEPTHOUGHT`, and no `rust/migration.json`, as a bot which skipped v0.3. Without the
start-up check, it would start without the room keys of matrix-nio's store, losing them unnoticed.

- Log: `__main__ [CRITICAL] Found the matrix-nio store of device DEEPTHOUGHT in ./store, which the bot hasn't moved to matrix-rust-sdk from: since 1.0.0 the room keys in it can't be taken over anymore. Run the last release with matrix-nio (v0.3) once first, which moves the bot, see "Upgrade paths" in docs/SETUP.md, or set matrix.accept_nio_room_key_loss: true to start anyway, keeping only the room keys in the key backup, exiting.`
- Check: the message up to `from`, no `Logged in as`, and an exit code other than 0.

With `matrix.accept_nio_room_key_loss: true` (manual, as it logs in as a new device), the bot starts after
`core.rust_migration [WARNING] Starting with the matrix-nio store of device DEEPTHOUGHT in ..., which the bot hasn't moved from (matrix.accept_nio_room_key_loss): its room keys are lost, only those in the key backup are kept`,
then moves to a new device as on earlier releases, without taking over room keys:
`core.rust_migration [WARNING] Moving the bot from its matrix-nio session DEEPTHOUGHT to a new session of matrix-rust-sdk, without the room keys of matrix-nio's store: messages from before the switch can only be decrypted with the key backup. This happens only once.`
A bot without a matrix-nio store, or which has moved from it (`rust/migration.json`), starts as usual: the bot of the
environment.

### Logins

After the timers' checks. The script runs three bot instances with only the plugin echo at the same time, so the lines of
their checks are printed interleaved: one logging in with a [password](#password-login), one with a [device
code](#device-code-login) and one with a [browser](#browser-login). It reads their output in `bot.out` in their folders,
which each start overwrites.

### Password login

`@loginbot:localhost:8481` in `password-bot/`. The script creates the account through hs1's admin API, or sets its password
again, which logs out all of its sessions.

#### `device code login on a homeserver without OAuth 2.0: bot stops`

The bot is started with `matrix.login: device_code`, which hs1 doesn't offer.

- Log: `core.rust_backend [ERROR] http://localhost:8081 doesn't offer logging in with a device code (the OAuth 2.0 device authorization grant), set matrix.login: password if it accepts the bot's password, or matrix.login: browser if it uses OAuth 2.0`
- Check: the line, and the bot's process ends within 30s.

#### `password login: bot logs in as a new device`

Started with a new store and `matrix.login: password`.

- Check: `Logged in as a new device {device}` and `Logged in as @loginbot:localhost:8481` within 60s.

#### `password login: bot's device is cross-signed`

- Check: alice's client sees the bot's device signed by its self-signing key.

#### `password login: bot answers`, `... after a restart`, `... after a deeply nested encrypted message`, `... after logging in again`, `... after switching to it`

alice in the encrypted room `password login {time}`: `!echo I'd far rather be happy than right any day`, `Time is an
illusion`, `So long, and thanks for all the fish`, `Lunchtime doubly so` and `The answer is forty-two`, each after the check
before it.

- Reply: `m.notice` with the words, nothing else

#### `password login: session restored after a restart`

- Check: `Logged in as @loginbot:localhost:8481`, without a new device.

#### `password login: bot starts again after a deeply nested encrypted message`

alice sends a message with content nested 124 levels deep as the last one to the encrypted room `password login nested
{time}`. The bot must not store it as the room's latest event, as matrix-sdk couldn't open the store anymore, see
`rust/vendor/README.md`. She sends `!echo So long, and thanks for all the fish` to the other room, and the bot is restarted.

- Check: the bot answers in the other room (`password login: bot answers after a deeply nested encrypted message`), and
  logs in after the restart.

#### `password login: bot logs in again as the same device after its session ended`

The script deletes the bot's device through hs1's admin API, which ends its session.

- Log:
  ```
  core.rust_backend [WARNING] The homeserver doesn't accept the bot's access token anymore, logging in again as {device}: Sync failed: ...
  core.rust_backend [WARNING] The homeserver had deleted the keys of the bot's device {device} with its session, uploaded them again
  core.rust_backend [INFO] Logged in as @loginbot:localhost:8481
  ```
- Check: the same device as before. matrix-sdk panics here without the vendored one's patch, see `rust/vendor/README.md`.

#### `password login: bot's device keys restored after logging in again`

- Check: within 25s, alice's client finds the device's keys on the homeserver, signed by the bot's self-signing key.

#### `password login: bot logs in again after its session ended while it was stopped`

The script stops the bot, deletes its device and starts it again. Setting up the encryption fails first, as the session has
ended:

- Log:
  ```
  core.rust_backend [ERROR] Error while connected to the homeserver, trying again in 15s: Could not query the bot's cross-signing keys: ...
  core.rust_backend [WARNING] The homeserver doesn't accept the bot's access token anymore, logging in again as {device}: Sync failed: ...
  core.rust_backend [INFO] Logged in as @loginbot:localhost:8481
  ```
- Check: the last two lines, with the device from before.

#### `password login: bot accepts verification requests afterwards`

alice requests to verify the bot in the room, a direct chat as nobody else is in it. The bot only accepts if it has set up
its encryption after logging in again.

- Log: `core.rust_backend [INFO] @alice:localhost:8481 requested verification in {room}`
- Check: the line within 15s.

#### `switching to the password login: bot logs in as the same device`

No homeserver of the environment offers both kinds of login: the script turns the saved session (`store/rust/session.json`)
into one as from OAuth 2.0 and starts the bot.

- Log: `core.rust_backend [WARNING] The bot's session can't go on with matrix.login: password, logging in again as {device}`
- Check: the line with the device from before, which is also the one in the new `session.json`.

### Device code login

Only with the OAuth 2.0 part of the environment. The bot is `@bot:localhost:8483` in `oauth-bot/` (`matrix.login: device_code`,
see [OAuth 2.0 setup](#oauth-20-setup-hs3-with-mas)). The script approves its logins as an admin
would: it logs in to MAS's pages as `bot` (password `bot`), enters the code the bot logged at `/link` and consents.
First it ends the sessions of earlier runs (`mas-cli manage kill-sessions bot`), so the bot is the account's only
session.

#### `device code login: bot logs the URL and the code`

The bot is started with a new store.

- Log:
  ```
  core.rust_backend [WARNING] Log in the bot as @bot:localhost:8483: open http://localhost:8493/link in a browser, log in as @bot:localhost:8483 and enter the code {code}, within 20 minutes
  ```
  MAS leaves out `verification_uri_complete` by default, with it the line adds ` (or open {url}, which includes the code)`.
- Check: the line, with MAS's `/link` page.

#### `device code login denied: bot stops`

The script denies the login with the code (`reject` on MAS's consent page).

- Log: `core.rust_backend [ERROR] The login of the bot as @bot:localhost:8483 has been denied`, then the bot exits.
- Check: the line, and the bot's process ends within 30s.

#### `device code login by another account: bot stops without a session`

The bot is started with a new store again, and the script approves its login as `zaphod`, as if the admin's browser was
logged in with another account.

- Log: `core.rust_backend [ERROR] The login was approved as @zaphod:localhost:8483, not as @bot:localhost:8483, the bot has logged out again: start it again, and log in as @bot:localhost:8483 in the browser, e.g. in a private window`
- Check: the line, the bot's process ends within 30s, and there's no `store/rust/session.json`.

#### `device code login: bot logs in once approved`

The bot is started with the same store again, logs a new code, and the script approves it. The bot registered itself as a
client of MAS on the start before, and uses the same client (`store/rust/oauth_client.json`). Its cross-signing keys of the
earlier run can't be read with the new store, so it replaces them (`replace_cross_signing_keys`). Without a password,
hs3 asks for the admin's approval (MSC4312), unless the keys were replaced less than 10 minutes ago:

- Log:
  ```
  core.rust_backend [INFO] Logged in as a new device {device}
  core.rust_backend [WARNING] Replacing the cross-signing keys of @bot:localhost:8483, which the bot can't read, as replace_cross_signing_keys is set.
  core.rust_backend [WARNING] Replacing the cross-signing keys of @bot:localhost:8483 needs an admin's approval: log in as @bot:localhost:8483 at http://localhost:8493/account/?action=org.matrix.cross_signing_reset and allow resetting the cross-signing keys, the bot tries again every 15s for 30 minutes
  core.rust_backend [INFO] Uploaded new cross-signing keys, the master key is {key}
  core.rust_backend [WARNING] Replacing the secret storage and key backup of @bot:localhost:8483, which the bot can't read, as replace_cross_signing_keys is set.
  core.rust_backend [WARNING] Created the recovery key of @bot:localhost:8483 in {path}: ...
  core.rust_backend [INFO] Logged in as @bot:localhost:8483
  ```
  When the approval is asked for, the script allows the reset as the admin would in the account's settings (MAS's
  GraphQL mutation `allowUserCrossSigningReset`), and the bot uploads its keys with its next try.
- Check: `Logged in as a new device {device}` and `Logged in as @bot:localhost:8483` within 120s.

#### `device code login: bot names its device`

- Check: the bot doesn't log `core.rust_backend [WARNING] Could not rename the bot's device {device} to nio-smith-device_code: {error}`,
  i.e. it renamed its device, which MAS names after the client, to `matrix.device_name`.

#### `device code login: bot's device is cross-signed`

- Check: alice's client sees the bot's device signed by its self-signing key.

#### `device code login: bot answers`

alice creates the encrypted room `device code login {time}` and invites `@bot:localhost:8483`, which joins (alice is its
botmaster). alice in it: `!echo So long, and thanks for all the fish`

- Reply: `m.notice` `So long, and thanks for all the fish`
- Check: `^So long, and thanks for all the fish$`

#### `device code login: session restored after a restart`

The bot is restarted with its store.

- Log: `core.rust_backend [INFO] Logged in as @bot:localhost:8483`, without a new code: the bot restores its OAuth 2.0
  session from `store/rust/session.json`.
- Check: the line within 60s, no code logged.

#### `device code login: bot answers after a restart`

alice in it: `!echo Don't panic`

- Reply: `m.notice` `Don't panic`
- Check: `^Don't panic$`

#### `device code login: bot answers after its access token expired`

The script waits 70s, longer than the access tokens' lifetime in the environment (60s). The SDK refreshes the bot's
access token with its refresh token when the homeserver rejects it. alice in it: `!echo Mostly harmless`

- Reply: `m.notice` `Mostly harmless`
- Check: `^Mostly harmless$`

#### `device code login: refreshed access token saved`

- Check: `store/rust/session.json` has been written since the restart: the bot saves the session with each refreshed
  token, otherwise it couldn't restore it after the next restart.

#### `device code login: bot logs in again as the same device after its session ended`

The script ends the bot's session in MAS (`mas-cli manage kill-sessions bot`), as an admin revoking its access would.
The bot's next request fails, refreshing its token too:

- Log:
  ```
  core.rust_backend [WARNING] The homeserver doesn't accept the bot's access token anymore, logging in again as {device}: Sync failed: failed to refresh token: Server returned error response: invalid_grant: ...
  core.rust_backend [WARNING] Log in the bot as @bot:localhost:8483: open http://localhost:8493/link in a browser, log in as @bot:localhost:8483 and enter the code {code}, within 20 minutes
  core.rust_backend [WARNING] The homeserver had deleted the keys of the bot's device {device} with its session, uploaded them again
  core.rust_backend [INFO] Logged in as @bot:localhost:8483
  ```
  The SDK also logs `matrix_sdk.authentication.oauth [WARNING] error refreshing an OAuth 2.0 token: ...` and
  `matrix_sdk.client.futures [ERROR] Token refresh: the refresh token was rejected: ...`, several times, before.
- Check: the script approves the new code, the device in `logging in again as {device}` is the one the bot logged in
  as, and `Logged in as @bot:localhost:8483` follows within 120s.

#### `device code login: bot's device keys restored after logging in again`

Ending the session deleted the bot's device on hs3, with its keys: logging in again as the same device creates it
again without keys, and the SDK, which uploaded them before, doesn't notice. The bot uploads them again and signs the
device with its self-signing key.

- Check: within 25s, alice's client finds the device's keys on the homeserver, signed by the bot's self-signing key.

matrix-nio keeps a device marked deleted when it reappears with the same keys, and wouldn't share room keys with it
anymore (matrix-rust-sdk adds it again as a new device): the script takes the device back in alice's client before the
next check.

#### `device code login: bot answers after logging in again`

alice in it: `!echo Share and enjoy`

- Reply: `m.notice` `Share and enjoy`
- Check: `^Share and enjoy$`

#### `switching from device codes to the browser: bot logs in as the same device`

The bot is started with its store and `matrix.login: browser`. It's registered as a client for device codes only, as all bots
which logged in with one are, and MAS refuses to log in such a client with a browser, so it registers again.

- Log: `core.rust_backend [WARNING] The bot's session can't go on with matrix.login: browser, logging in again as {device}`,
  then the line of the [browser login](#browser-login), whose address the script opens and approves.
- Check: the lines, with the device from before.

#### `device code login: bot answers after switching to browser`

alice in it: `!echo Resistance is useless`

- Reply: `m.notice` `Resistance is useless`

#### `device code login: session goes on after switching to browser and back`

- Check: started with `matrix.login: device_code` again, the bot logs `Logged in as @bot:localhost:8483` without a new code: the
  client registered for the login with a browser can do both.

#### `device code login: bot registers again if the server doesn't know it`

As if MAS had been set up again: the bot gets a new store with only an `oauth_client.json`, holding a client ID MAS doesn't know.

- Log: `core.rust_backend [WARNING] Could not start logging in: ... invalid_client: ..., registering the bot again`, then a new
  code at once.
- Check: the bot logs in once approved, and `oauth_client.json` holds another client ID.

#### `switching from a password to the device code login: bot logs in as the same device`

hs3 offers no password login: the bot gets a new store with only a session as from one, issued by MAS
(`mas-cli manage issue-compatibility-token`).

- Log: `core.rust_backend [WARNING] The bot's session can't go on with matrix.login: device_code, logging in again as {device}`
- Check: the line, and the bot logs in as the session's device once approved.

#### `device code login: no code from the browser in the bot's output`

- Check: none of the bot's output since the first check contains a code the bot got from the browser when it was switched to
  that login.

#### Expired code (manual)

Not scripted, as MAS's codes expire after 20 minutes. Start the second bot instance with a new store
(`rm -rf ~/nio-smith-test/oauth-bot/store`, then `main.py config.yaml` in `oauth-bot/`) and don't approve: after 20
minutes it logs `core.rust_backend [WARNING] The code expired without approval, the bot requests a new one` and a new
code right away, after the next 20 minutes `... requests a new one in 1 minute`, then in 5, 15 and 60 minutes, and
every 60 minutes after that. Approving one of the later codes logs the bot in as usual.

### Browser login

The same checks as for the [device code login](#device-code-login), with `browser login` instead of `device code login` in their
names, for `@browserbot:localhost:8483` in `browser-bot/` (`matrix.login: browser`). What differs:

- The first check is `browser login: bot logs the URL`. Instead of a code, the bot logs an address:
  ```
  core.rust_backend [WARNING] Log in the bot as @browserbot:localhost:8483: open http://localhost:8493/authorize?... in a browser and log in as @browserbot:localhost:8483, within 20 minutes. If the browser runs on another machine than the bot, it can't open the last page, at http://127.0.0.1:{port}/: copy that page's address and run on the bot's machine: curl '<address>'
  ```
  The script opens it logged in to MAS and consents, or takes the link to cancel. MAS then redirects to
  `http://127.0.0.1:{port}/?state=...&code=...` (denied: `?error=access_denied&state=...`), which the script requests as the
  browser would.
- `switching from the browser to device codes: session goes on`: no new login, as the bot's client is registered for both.

It has these checks in addition:

#### `browser login: other requests refused while it's waiting`

Before its first approved login, the script sends the bot requests which aren't the browser's.

- Check: no state, a wrong one or two: 400, another path: 404, `POST`: 405, the same port of `127.0.0.2`: no connection. The
  login works afterwards.

#### `browser login: browser gets an answer`

- Check: status 200 for the denied login, the one by another account and the approved one.

#### `browser login: port closed afterwards`

- Check: no connection to the port of the last login.

#### Expired address (manual)

As with an [expired code](#expired-code-manual): the bot logs `core.rust_backend [WARNING] The address expired without approval, the
bot requests a new one`, then a new address. The page of the old one says `This isn't the address of the login the bot is
waiting for: use the address it logged last.` To see it sooner, lower `BROWSER_LOGIN_SECONDS` in `core/rust_backend.py`.

#### `all of the bot's messages could be decrypted`

- Check: none of the events the bot sent to alice, bob and carol during the run is undecryptable (`MegolmEvent`), nor
  those the bots of the [logins](#logins) sent to alice. `alice-unsigned` isn't checked, as it doesn't get the room
  keys.

#### `all events of the bot are well-formed`

- Check: every event the bots sent to the test users during the run has the fields its type needs, of the right types
  (`tests/event_format.py`): messages, edits and their new content, images with their captions, reactions, relations and
  `m.mentions`. Homeservers accept anything, but some clients, e.g. Sable, can't show a message with a malformed field,
  while others, e.g. Element, do.

#### `no unexpected errors or warnings in the bot's log`

- Check: see [Errors and warnings](#errors-and-warnings). It covers everything since the bot's start. The bots of the
  logins have a check each, once they're stopped: `password login: no unexpected errors or warnings in the bot's log`, the
  same for `device code login` and `browser login`, and the bot which doesn't start has
  `unmigrated matrix-nio store refused: no other errors or warnings`.
