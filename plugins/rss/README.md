Plugin: rss
===
Subscribe rooms to RSS and Atom feeds. The bot checks the feeds every 5 minutes and posts their new items, with a link,
a preview of their summary, their author and date, or with their titles only, in one line each. Moderators (power level 50) add and remove feeds, everyone can list
them.

When a feed is added, the bot posts its most recent item. Its other current items are taken as seen, only items added
later are posted, the most recent first. If a feed has more new items than `max_items`, the most recent ones are posted
and the others counted.

An item counts as seen if its id, its link, or its title and date are known, as some feeds change ids or links. Items
older than the most recent item seen before aren't posted either. Feeds collecting items from other sources may add
items with older dates; these are skipped.

Each feed is fetched once per check, also if several rooms are subscribed to it, and only downloaded again if it has
changed (`ETag`, `Last-Modified`). Subscriptions move to the replacement of an upgraded room.

What the bot remembers of a feed is stored in `rss.json`, less than 300 kB per feed, whatever the feed contains: instead of long
ids and links (more than about 100 characters) their hash is stored. Titles and labels are cut off after 100 characters.

## Commands

### rss_add (Power Level: 50)
Usage: `!rss_add [--titles] <url> [label]`  
Subscribe the room to a feed, optionally with a label shown instead of the feed's title, and post its most recent
item. With `--titles`, its new items are posted with their titles only, see [rss_titles](#rss_titles-power-level-50).

Example: `!rss_add https://blackmesa.example.org/feed.xml Black Mesa blog`
> Subscribed to **[Black Mesa blog](https://blackmesa.example.org/)** (10 items). New items will be posted here.
>
> The most recent item:
>
> **[Anomalous materials test scheduled](https://blackmesa.example.org/2026/12/anomalous-materials-test)**  
> On Monday, the anomalous materials team will analyse an unusually pure sample in test chamber C. All personnel are asked to report on time…  
> *Dr. Isaac Kleiner · 2026-12-01 09:30*

Example: errors  
`!rss_add https://example.org/page`
> Could not subscribe to https://example.org/page: not an RSS or Atom feed

Other errors are reported the same way, e.g. `only http and https urls are supported`. A feed the room is subscribed to
already is answered with `This room is subscribed to Black Mesa blog already.`, a room at `max_feeds` with
`This room is subscribed to 20 feeds, the maximum. Remove one first.`

### rss_remove (Power Level: 50)
Usage: `!rss_remove <url or number>`  
Unsubscribe the room from a feed, given by its url or its number in `rss_list`.

Example: `!rss_remove 1`
> Unsubscribed from Black Mesa blog.

A feed the room isn't subscribed to is answered with `This room isn't subscribed to 3.`

### rss_titles (Power Level: 50)
Usage: `!rss_titles <url or number> [on|off]`  
Post only the titles of a feed's new items, one line each with the feed's name and the item's author and date, or with
`off` with previews again. Works for feeds the room is subscribed to already, given by their url or their number in
`rss_list`.

Example: `!rss_titles 1`
> New items of Black Mesa blog are posted with their titles only.

Example: `!rss_titles 1 off`
> New items of Black Mesa blog are posted with previews.

A feed the room isn't subscribed to is answered with `This room isn't subscribed to 3.`

### rss_check (Power Level: 50)
Usage: `!rss_check`  
Check the room's feeds now instead of waiting for the next check, post their new items and report how many there were,
and which feeds couldn't be checked.

Example: `!rss_check`  
The new items are posted as described in [New items](#new-items), then the result:
> Checked 2 feeds: 3 new items.  
> ⚠️ Aperture Science blog: HTTP status 503

Without new items, it reads `Checked 2 feeds: no new items.`, without feeds
``This room isn't subscribed to any feeds. Add one with `rss_add [--titles] <url> [label]`.``

### rss_list
Usage: `!rss_list`  
List the room's feeds, numbered, with a warning for feeds that couldn't be checked the last time, and feeds posting
titles only marked `(titles only)`.

Feeds are read in a process of their own. One that needs more than 15 seconds of CPU time or 256 MiB of memory is given
up, with the warning `it takes too long to read` or `it takes too much memory to read`, and tried again with the next check.
Of feeds with more than 1000 items, the newest 1000 are read, or the first ones if not all of them have a date.

Example: `!rss_list`
> **Feeds of this room** (checked every 5 minutes)  
> 1. [Black Mesa blog](https://blackmesa.example.org/): https://blackmesa.example.org/feed.xml  
> 2. [Aperture Science blog](https://aperture.example.org/): https://aperture.example.org/atom.xml (titles only) ⚠️ HTTP status 503

## Automatic messages

### New items
With each check, the new items of each feed are posted to the subscribed rooms, the most recent first, without link
previews:
> **[Black Mesa blog](https://blackmesa.example.org/)**: 2 new items
>
> **[Sector C closed until further notice](https://blackmesa.example.org/2026/12/sector-c-closed)**  
> After an incident during Monday's test, Sector C is closed. Please stay clear of the test chamber.  
> *Dr. Isaac Kleiner · 2026-12-08 10:00*
>
> **[Hazard course for new employees](https://blackmesa.example.org/2026/12/hazard-course)**  
> What every new employee needs to know about the H.E.V. suit…  
> *Barney Calhoun · 2026-12-05 16:45*

If there are more new items than `max_items`, the message ends with e.g. `*3 older new items not shown*`.

Feeds set to titles only (`rss_titles`, `rss_add --titles`) post one line per item:
> **[Aperture Science blog](https://aperture.example.org/)**: [The cake is a lie](https://aperture.example.org/2026/12/cake) · *GLaDOS · 2026-12-08 10:00*  
> **[Aperture Science blog](https://aperture.example.org/)**: [Portal gun recall](https://aperture.example.org/2026/12/recall) · *Cave Johnson · 2026-12-05 16:45*

## Configuration
`rss.yaml`, all items are optional:
- `check_interval`: minutes between checks of the feeds, at least 1 (default: 5)
- `power_level`: power level required for `rss_add`, `rss_remove`, `rss_titles` and `rss_check` (default: 50)
- `max_items`: maximum number of new items posted per feed and check (default: 5)
- `preview_length`: maximum length of an item's preview, in characters (default: 300)
- `max_feeds`: maximum number of feeds per room (default: 20)
- `max_feeds_total`: maximum number of feeds of all rooms (default: 200)
- `allow_private_addresses`: allow feeds on loopback, private and other non-public addresses (default: false). Feeds'
  content is posted to the room, so by default the bot refuses urls that would let room moderators read services in
  its own network. Redirects are checked as well.

## External Requirements
- [feedparser](https://pypi.org/project/feedparser/) to read RSS and Atom feeds
- [aiohttp](https://pypi.org/project/aiohttp/) to fetch them
