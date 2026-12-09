Plugin: federation_status
===
Checks federation-status of all connected homeservers and posts alerts if they become unreachable or get back online.  
It will also post warnings to rooms if a homeserver's certificate is about to expire.

## Commands

### federation_status
Usage: `!federation [global]`  
Display the current federation status and certificate expiry date of all homeservers in the room. When called with 
the otional `global` parameter, displays information about all homeservers known to the bot.

Example: `!federation`
> Federation status (this room only):  
> **example.org online**. **Server**: Synapse (1.140.0). **Cert expiry**: 2027-02-14 11:02:33 (75 days, 14:21:07.512310). **Users**: 3.  
> **blackmesa.example.com warning**. **Server**: Synapse (1.139.2). **Cert expiry**: 2026-12-05 08:00:00 (3 days, 11:18:34.105200). **Users**: 1.  
> **nostromo.example.net offline (last alive: 2026-11-30 21:15:02.123456)**. **Users**: 2.

Server names are green if they're online, yellow if their certificate expires within `warn_cert_expiry` days, red if
they're offline or their certificate has expired, which reads `**Cert expiry**: 2026-12-05 08:00:00 (expired)`. The
certificate expiry is left out if no certificate could be retrieved. Servers that have joined since the last check read `new.example.org: not checked yet.`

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
With `report_connectivity_changes`, the bot posts to each room when one of its servers goes offline:
> Federation error: nostromo.example.net offline.  
> Isolated users: [ripley](https://matrix.to/#/@ripley:nostromo.example.net), [dallas](https://matrix.to/#/@dallas:nostromo.example.net).

and when it's back:
> Federation recovery: nostromo.example.net back online.  
> Welcome back, [ripley](https://matrix.to/#/@ripley:nostromo.example.net), [dallas](https://matrix.to/#/@dallas:nostromo.example.net).

### Expiring certificates
The bot reads the certificates of all addresses a server's federation API is reached at, over IPv4 and IPv6, as the
federation tester resolves them (from `.well-known`, SRV records or the server name), and keeps the earliest expiry date.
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
- `federation_tester_url`: Optional url of [federation-tester](https://github.com/matrix-org/matrix-federation-tester)
- `report_connectivity_changes`: whether to post messages to rooms when servers go offline / come back online (default:
  False)

## External Requirements
- [cryptography](https://pypi.org/project/cryptography/) to read the expiry dates of certificates