Plugin: federation_status
===
Checks federation-status of all connected homeservers and posts alerts if they become unreachable or get back online.  
It will also post warnings to rooms if a homeserver's certificate is about to expire.

## How servers are checked
The bot checks the homeservers itself:
- it resolves the address of each server's federation API as homeservers do
  ([spec](https://spec.matrix.org/latest/server-server-api/#resolving-server-names)): IP addresses and server names
  with a port are used as they are, otherwise the server name's `/.well-known/matrix/server` may delegate it to another
  hostname, whose SRV records (`_matrix-fed._tcp`, or the deprecated `_matrix._tcp`) name the hosts and ports, or port
  8448 is used
- it uses up to 8 of these hosts, those with the highest priority, and up to 8 of their IPv4 and IPv6 addresses
- it reads the certificates of these addresses, and keeps the earliest expiry date
- it queries the server's keys (`/_matrix/key/v2/server`) and version (`/_matrix/federation/v1/version`), verifying
  the certificate like homeservers do (`verify_certificates`). The server is online if one of its addresses answers
  with valid keys of that server, which haven't expired and are signed with one of them. This may take up to 60 seconds
  for a server, otherwise it's offline with `check not finished within 60 seconds`.

As these checks are done from where the bot runs, they may differ from what its homeserver sees, e.g. if the
homeserver runs on another machine, uses a proxy or a federation allow list. So the bot also asks its homeserver for
the profile of one of each server's users (`check_homeserver`), which the homeserver fetches from that server over
federation: if it fails with a server error (e.g. Synapse's `Failed to fetch profile`, HTTP 502), the homeserver can't
reach the server. Any other answer, even if the server doesn't know the user or refuses the request, means that it's
reachable. The homeserver's own server isn't checked this way. Where the bot and its homeserver disagree, the
homeserver's view decides whether users are isolated.

A [federation tester](https://github.com/matrix-org/matrix-federation-tester) (`federation_tester_url`) is asked for a
third opinion, about two kinds of servers only, so that it doesn't learn the names of all servers the bot shares rooms
with:
- servers the bot or its homeserver doesn't reach: if the federation tester reaches them, the problem is probably on
  our side, otherwise on theirs
- the bot's homeserver, for a view from outside: whether other servers can reach it, which the bot can't check from
  where it runs. If the federation tester doesn't reach it, it's reported as offline.

## Commands

### federation
Usage: `!federation [global]`  
Display the current federation status and certificate expiry date of all homeservers in the room. When called with 
the optional `global` parameter, displays information about all homeservers known to the bot.

Example: `!federation`
> Federation status (this room only):  
> **example.org online**. **Server**: Synapse (1.140.0). **Federation tester**: reachable. **Cert expiry**: 2027-02-14 11:02:33 (75 days, 14:21:07.512310). **Users**: 3.  
> **blackmesa.example.com warning**. **Server**: Synapse (1.139.2). **Cert expiry**: 2026-12-05 08:00:00 (3 days, 11:18:34.105200). **Users**: 1.  
> **nostromo.example.net offline (last alive: 2026-11-30 21:15:02.123456)**. **Error**: [2001:db8::42]:8448: connection refused; 192.0.2.42:8448: timeout. **Error from example.org**: Failed to fetch profile (HTTP 502). **Federation tester**: unreachable as well: 192.0.2.42:8448: dial tcp: i/o timeout. **Users**: 2.  
> **aperture.example.com unreachable from example.org**. **Server**: Synapse (1.166.0). **Error from example.org**: Failed to fetch profile (HTTP 502). **Federation tester**: reachable, probably a problem on example.org's side. **Cert expiry**: 2027-01-20 10:00:00 (40 days, 9:12:44.208113). **Users**: 1.  
> **zion.example.net online, unreachable from the bot**. **Error**: 198.51.100.7:8448: timeout. **Federation tester**: reachable, probably a problem on the bot's side. **Users**: 4.

Server names are green if they're online, yellow if their certificate expires within `warn_cert_expiry` days or only
the bot's homeserver reaches them, red if they're offline, the bot's homeserver (example.org) doesn't reach them, or
their certificate has expired, which reads `**Cert expiry**: 2026-12-05 08:00:00 (expired)`. The
certificate expiry is left out if no certificate could be retrieved. Offline servers show why, for each of their
addresses (e.g. `connection refused`, `timeout`, `invalid certificate: certificate has expired`), `last alive: never`
if they have never been online. Servers that have joined since the last check read `new.example.org: not checked yet.`

Example: all homeservers known to the bot  
`!federation global`
> Federation status (all known rooms):  
> …

### federation_update
Usage: `!federation_update`  
Check all homeservers now, instead of waiting for their data to reach `server_max_age`. There's no reply, changes are
posted as described below.

## Automatic messages

### Servers going offline and coming back
With `report_connectivity_changes`, the bot posts to each room when the bot's homeserver no longer reaches one of its
servers (or the bot, if its homeserver can't be asked):
> Federation error: nostromo.example.net offline.  
> Isolated users: [ripley](https://matrix.to/#/@ripley:nostromo.example.net), [dallas](https://matrix.to/#/@dallas:nostromo.example.net).

If the bot still reaches it, the problem is probably on the homeserver's side:
> Federation error: aperture.example.com unreachable from example.org, though the bot reaches it.  
> Isolated users: [chell](https://matrix.to/#/@chell:aperture.example.com).

The federation tester's opinion is added if it has one, `The federation tester reaches it, so the problem is probably
on example.org's side.` or `The federation tester doesn't reach it either.` When it doesn't reach the bot's homeserver:
> Federation error: example.org (the bot's homeserver) unreachable from the federation tester, other servers may not reach it: 198.51.100.1:8448: dial tcp: connection refused  
> Cut off from example.org: [ripley](https://matrix.to/#/@ripley:nostromo.example.net), [freeman](https://matrix.to/#/@freeman:blackmesa.example.com).

and when it does again:
> Federation recovery: example.org (the bot's homeserver) reachable from the federation tester again.  
> Reconnected with example.org: [ripley](https://matrix.to/#/@ripley:nostromo.example.net), [freeman](https://matrix.to/#/@freeman:blackmesa.example.com).

For the bot's homeserver, the messages list the room's users on other servers, as they're cut off from its users, and
are only posted to rooms with such users. The bot itself is never listed.

and when it's back:
> Federation recovery: nostromo.example.net back online.  
> Welcome back, [ripley](https://matrix.to/#/@ripley:nostromo.example.net), [dallas](https://matrix.to/#/@dallas:nostromo.example.net).

### Expiring certificates
When the certificate of one of a room's servers expires within `warn_cert_expiry` days (also 1 day and 10 minutes
before):
> Federation warning: blackmesa.example.com's certificate will expire on 2026-12-05 08:00:00 (in 3 days, 11:18:34.105200)  
> [freeman](https://matrix.to/#/@freeman:blackmesa.example.com) will be isolated until the server's certificate has been renewed.

and once after it has expired:
> Federation warning: blackmesa.example.com's certificate expired on 2026-12-05 08:00:00  
> [freeman](https://matrix.to/#/@freeman:blackmesa.example.com) is isolated until the server's certificate has been renewed.

For the bot's homeserver, the room's users on other servers are listed: `… will be cut off from example.org until the
server's certificate has been renewed.`

## Configuration
This plugin allows configuration in `federation_status.yaml`:
- `room_list`: Optional list of rooms to enable federation_status on. Active on all rooms by default.
- `allow_private_addresses`: check servers on loopback, private and other non-public addresses, e.g. homeservers in the
  bot's own network (default: `False`): without it, they're reported as offline, with `no address found`
- `power_level`: power level required for `federation_update` and `federation global` (default: 50)
- `warn_cert_expiry`: Optional warn time in days before a federating server's cert expires (default: 7)
- `server_max_age`: Optional maximum age of a server's data in minutes before checking it again (default: 60)
- `check_frequency`: Optional frequency in minutes to check servers having reached server_max_age (default: 5)
- `server_ignore_list`: Optional list of servers to ignore, for example: ["nostromo.example.net", "blackmesa.example.com"]
- `federation_tester_url`: Optional url of a [federation tester](https://github.com/matrix-org/matrix-federation-tester)
  asked about the bot's homeserver and servers the bot or its homeserver doesn't reach (default:
  `https://federationtester.matrix.org`), empty to never ask one
- `check_homeserver`: whether to also check if the bot's homeserver reaches the servers, by requesting the profile of
  one of their users (default: True)
- `verify_certificates`: whether to verify the servers' certificates when checking them from the bot, servers with
  invalid ones are offline, like for homeservers verifying them (default: True). Turn it off if the bot's homeserver
  doesn't verify them either (`federation_verify_certificates: false` in Synapse).
- `report_connectivity_changes`: whether to post messages to rooms when servers go offline / come back online (default:
  False)

## External Requirements
- [cryptography](https://pypi.org/project/cryptography/) to read the expiry dates of certificates
- [dnspython](https://pypi.org/project/dnspython/) to look up SRV records
- [aiohttp](https://pypi.org/project/aiohttp/) to query the homeservers
