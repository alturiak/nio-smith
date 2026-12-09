Plugin: federation_status
===
Checks federation-status of all connected homeservers and posts alerts if they become unreachable or get back online.  
It will also post warnings to rooms if a homeserver's certificate is about to expire.

## How servers are checked
The bot checks the homeservers itself, without any external service:
- it resolves the address of each server's federation API as homeservers do
  ([spec](https://spec.matrix.org/latest/server-server-api/#resolving-server-names)): IP addresses and server names
  with a port are used as they are, otherwise the server name's `/.well-known/matrix/server` may delegate it to another
  hostname, whose SRV records (`_matrix-fed._tcp`, or the deprecated `_matrix._tcp`) name the hosts and ports, or port
  8448 is used
- it reads the certificates of all IPv4 and IPv6 addresses of these hosts, and keeps the earliest expiry date
- it queries the server's keys (`/_matrix/key/v2/server`) and version (`/_matrix/federation/v1/version`), verifying
  the certificate like homeservers do (`verify_certificates`). The server is online if one of its addresses answers
  with valid keys of that server, which haven't expired. The keys' signatures aren't verified.

As these checks are done from where the bot runs, they may differ from what its homeserver sees, e.g. if the
homeserver runs on another machine, uses a proxy or a federation allow list. So the bot also asks its homeserver for
the profile of one of each server's users (`check_homeserver`), which the homeserver fetches from that server over
federation: if it fails with a server error (e.g. Synapse's `Failed to fetch profile`, HTTP 502), the homeserver can't
reach the server. Any other answer, even if the server doesn't know the user or refuses the request, means that it's
reachable. The homeserver's own server isn't checked this way. Where the bot and its homeserver disagree, the
homeserver's view decides whether users are isolated.

Alternatively, the servers can be checked with a
[federation tester](https://github.com/matrix-org/matrix-federation-tester), which also verifies the keys' signatures
(`federation_tester_url`). It checks from where it runs and learns the names of all servers the bot shares rooms with.
The bot still reads the certificates itself, from the addresses the federation tester reports.

## Commands

### federation_status
Usage: `!federation [global]`  
Display the current federation status and certificate expiry date of all homeservers in the room. When called with 
the otional `global` parameter, displays information about all homeservers known to the bot.

Example: `!federation`
> Federation status (this room only):  
> **example.org online**. **Server**: Synapse (1.140.0). **Cert expiry**: 2027-02-14 11:02:33 (75 days, 14:21:07.512310). **Users**: 3.  
> **blackmesa.example.com warning**. **Server**: Synapse (1.139.2). **Cert expiry**: 2026-12-05 08:00:00 (3 days, 11:18:34.105200). **Users**: 1.  
> **nostromo.example.net offline (last alive: 2026-11-30 21:15:02.123456)**. **Error**: [2001:db8::42]:8448: connection refused; 192.0.2.42:8448: timeout. **Error from example.org**: Failed to fetch profile (HTTP 502). **Users**: 2.  
> **aperture.example.com unreachable from example.org**. **Server**: Synapse (1.166.0). **Error from example.org**: Failed to fetch profile (HTTP 502). **Cert expiry**: 2027-01-20 10:00:00 (40 days, 9:12:44.208113). **Users**: 1.  
> **zion.example.net online, unreachable from the bot**. **Error**: 198.51.100.7:8448: timeout. **Users**: 4.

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

## Configuration
This plugin allows configuration in `federation_status.yaml`:
- `room_list`: Optional list of rooms to enable federation_status on. Active on all rooms by default.
- `warn_cert_expiry`: Optional warn time in days before a federating server's cert expires (default: 7)
- `server_max_age`: Optional maximum age in minutes of a server's data in minutes before checking it again (default: 60)
- `check_frequency`: Optional frequency in minutes to check servers having reached server_max_age (default: 5)
- `server_ignore_list`: Optional list of servers to ignore, for example: ["nostromo.example.net", "blackmesa.example.com"]
- `federation_tester_url`: Optional url of a [federation tester](https://github.com/matrix-org/matrix-federation-tester)
  to check the servers with, e.g. `https://federationtester.matrix.org`, instead of checking them from the bot (default:
  none)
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