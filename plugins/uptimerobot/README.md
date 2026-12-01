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

A status page may have a daily downtime, e.g. for nightly backups: outages starting in it aren't posted, nor their
recoveries. If a monitor is still down when the downtime ends, its outage is posted then.

Each status page is fetched once per check, also if several rooms monitor it. Status pages move to the replacement of
an upgraded room.

## Commands

### uptime
Usage: `uptime [number or url]`  
Post the status of the room's status pages, one message each, or of one of them, given by its number or url. Any other
status page can be given by its url, too.

### uptime_list
Usage: `uptime_list`  
List the status pages this room monitors, numbered for `uptime_remove` and `uptime_downtime`, with their number of
monitors, their downtimes and a warning for status pages that couldn't be checked the last time. The status pages
aren't fetched for this.

### uptime_add (Power Level: 50)
Usage: `uptime_add <url>`  
Monitor a status page in this room, given by its url or key, and post its status.

Example: `uptime_add https://stats.uptimerobot.com/5pxvyX9TDZ`

### uptime_remove (Power Level: 50)
Usage: `uptime_remove <number or url>`  
Stop monitoring a status page, given by its number in `uptime_list` or its url.

### uptime_downtime (Power Level: 50)
Usage: `uptime_downtime [number or url] <HH:MM-HH:MM|off>`  
Set a status page's daily downtime, in the bot's time zone, or remove it with `off`. A downtime may extend past
midnight, e.g. `23:30-01:00`. The status page may be left out if the room monitors only one.

Example: `uptime_downtime 1 05:15-05:30`

## Configuration
`uptimerobot.yaml`, all items are optional:
- `check_interval`: minutes between checks of the status pages, at least 1 (default: 1)
- `power_level`: power level required for `uptime_add`, `uptime_remove` and `uptime_downtime` (default: 50)
- `max_dashboards`: maximum number of status pages per room (default: 10)
- `bar_days`: number of days shown as bars in the overview, 0 to leave them out (default: 30)
- `base_url`: where status pages are served (default: `https://stats.uptimerobot.com`). Only status pages there can
  be added, the tests serve their own.

## External Requirements
None, it uses [aiohttp](https://pypi.org/project/aiohttp/), which comes with matrix-nio.
