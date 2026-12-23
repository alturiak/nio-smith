Plugin: uptimerobot
===
Monitor [UptimeRobot](https://uptimerobot.com) status pages, e.g. https://stats.uptimerobot.com/5pxvyX9TDZ. The bot
checks them every minute and posts when a monitor goes down, with UptimeRobot's reason (e.g. `503 Service Unavailable`
or `Port closed`), and when it's up again, with the duration of the outage. Moderators (power level 50) add and remove
status pages, everyone can list them and post an overview of their status.

Both are styled like UptimeRobot's status pages: the overall status (`All systems Operational`, `Some systems down`),
a coloured dot, uptime and status per monitor and the uptime of the last 30 days as coloured bars.

When a status page is added, its current outages are taken as known: only outages starting later are posted, and
recoveries of all outages. Several outages and recoveries found by the same check are posted in one message.

Monitors added to or removed from a status page are posted, too.

A status page may have a daily downtime, e.g. for nightly backups: outages starting in it aren't posted, nor their
recoveries. If a monitor is still down when the downtime ends, its outage is posted then.

Each status page is fetched once per check, also if several rooms monitor it. Status pages move to the replacement of
an upgraded room.

## Commands

### uptime
Usage: `!uptime [number or url]`  
Post the status of the room's status pages, one message each, or of one of them, given by its number or url. Any other
status page can be given by its url, too.

Example: `!uptime https://stats.uptimerobot.com/5pxvyX9TDZ`
> **[Aperture Science Status](https://stats.uptimerobot.com/5pxvyX9TDZ)**  
> ● All systems Operational  
> ● **GLaDOS** · 99.500% · Operational  
> ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮  
> ● **Turrets** · 100.000% · Operational  
> ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮  
> ● **Cake dispenser** · 100.000% · Paused  
> ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮  
> *Up: 2 · Down: 0 · Paused: 1 · last 30 days*

The dots, statuses, uptimes and bars are coloured like on UptimeRobot's status pages: up green, uptimes of 99-100% light
green, 95-99% orange, down red, paused grey. A monitor that is down reads e.g. `● **GLaDOS** · 98.120% · Down for 12 min`.
If the room monitors several status pages, their overviews are numbered (`1. Aperture Science Status`), and the footer shows
their downtime (`outages aren't posted 05:15–05:30`) and the error of their last check, if it failed.

Without status pages in the room, the bot answers
`This room doesn't monitor any status pages. Moderators can add one with uptime_add <url>.`, for a url on another site
`https://example.org/abcdef is not a status page on https://stats.uptimerobot.com.`

### uptime_list
Usage: `!uptime_list`  
List the status pages this room monitors, numbered for `uptime_remove` and `uptime_downtime`, with their number of
monitors, their downtimes and a warning for status pages that couldn't be checked the last time. The status pages
aren't fetched for this.

Example: `!uptime_list`
> **Status pages of this room** (checked every minute)  
> 1. [Aperture Science Status](https://stats.uptimerobot.com/5pxvyX9TDZ) · 3 monitors  
> 2. [Black Mesa Status](https://stats.uptimerobot.com/AbCdEfGhIj) · 1 monitor · outages aren't posted 05:15–05:30 · ⚠️ no response within 20s

### uptime_add (Power Level: 50)
Usage: `!uptime_add <url>`  
Monitor a status page in this room, given by its url or key, and post its status.

Example: `!uptime_add https://stats.uptimerobot.com/5pxvyX9TDZ`
> Monitoring **Aperture Science Status** (3 monitors). Outages and recoveries will be posted here.
>
> **[Aperture Science Status](https://stats.uptimerobot.com/5pxvyX9TDZ)**  
> ● All systems Operational  
> ● **GLaDOS** · 99.500% · Operational  
> ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮  
> ● **Turrets** · 100.000% · Operational  
> ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮  
> ● **Cake dispenser** · 100.000% · Paused  
> ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮  
> *Up: 2 · Down: 0 · Paused: 1 · last 30 days*

A status page the room monitors already is answered with `This room monitors Aperture Science Status already.`, an unknown one
with `Could not add https://stats.uptimerobot.com/unknownkey: status page not found`, a room at `max_dashboards` with
`This room monitors 10 status pages, the maximum. Remove one first.`

### uptime_remove (Power Level: 50)
Usage: `!uptime_remove <number or url>`  
Stop monitoring a status page, given by its number in `uptime_list` or its url.

Example: `!uptime_remove 1`
> Stopped monitoring Aperture Science Status.

A status page the room doesn't monitor is answered with `This room doesn't monitor 3.`

### uptime_downtime (Power Level: 50)
Usage: `!uptime_downtime [number or url] <HH:MM-HH:MM|off>`  
Set a status page's daily downtime, in the bot's time zone, or remove it with `off`. A downtime may extend past
midnight, e.g. `23:30-01:00`. The status page may be left out if the room monitors only one.

Example: `!uptime_downtime 1 05:15-05:30`
> Outages of Aperture Science Status starting between 05:15 and 05:30 won't be posted, unless they last beyond 05:30.

Example: `!uptime_downtime 1 off`
> Removed the downtime of Aperture Science Status, all outages will be posted.

Invalid input is answered with the usage, e.g.
`Usage: uptime_downtime [number or url] <HH:MM-HH:MM|off>, e.g. uptime_downtime 1 05:15-05:30`.

## Automatic messages

### Outages and recoveries
With each check, outages and recoveries are posted to the rooms monitoring the status page, styled like the overview,
followed by the overall status:
> **[Aperture Science Status](https://stats.uptimerobot.com/5pxvyX9TDZ)**  
> ● **GLaDOS** is **Down** · 503 Service Unavailable · since 13:05  
> *Some systems down*

> **[Aperture Science Status](https://stats.uptimerobot.com/5pxvyX9TDZ)**  
> ● **GLaDOS** is **Up** again · down for 12 min  
> *All systems Operational*

The time an outage started includes the date if it isn't today. Several changes found by the same check are listed in
one message.

### Added and removed monitors
Monitors added to or removed from the status page are posted the same way, also during its downtime. A removed monitor is
posted once two checks in a row haven't found it:
> **[Aperture Science Status](https://stats.uptimerobot.com/5pxvyX9TDZ)**  
> ➕ **Companion Cube** added  
> ➖ **Cake dispenser** removed  
> *All systems Operational*

## Configuration
`uptimerobot.yaml`, all items are optional:
- `check_interval`: minutes between checks of the status pages, at least 0.5 (default: 1)
- `power_level`: power level required for `uptime_add`, `uptime_remove` and `uptime_downtime` (default: 50)
- `max_dashboards`: maximum number of status pages per room (default: 10)
- `max_dashboards_total`: maximum number of status pages of all rooms (default: 50)
- `bar_days`: number of days shown as bars in the overview, 0 to leave them out (default: 30)
- `base_url`: where status pages are served (default: `https://stats.uptimerobot.com`). Only status pages there can
  be added, the tests serve their own.

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) to query UptimeRobot's status pages
