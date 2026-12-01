Plugin: rss
===
Subscribe rooms to RSS and Atom feeds. The bot checks the feeds every 5 minutes and posts their new items, with a link,
a preview of their summary, their author and date. Moderators (power level 50) add and remove feeds, everyone can list
them.

When a feed is added, the bot posts its most recent item. Its other current items are taken as seen, only items added
later are posted, the most recent first. If a feed has more new items than `max_items`, the most recent ones are posted
and the others counted.

An item counts as seen if its id, its link, or its title and date are known, as some feeds change ids or links. Items
older than the most recent item seen before aren't posted either. Feeds collecting items from other sources may add
items with older dates; these are skipped.

Each feed is fetched once per check, also if several rooms are subscribed to it, and only downloaded again if it has
changed (`ETag`, `Last-Modified`). Subscriptions move to the replacement of an upgraded room.

## Commands

### rss_add (Power Level: 50)
Usage: `rss_add <url> [label]`  
Subscribe the room to a feed, optionally with a label shown instead of the feed's title, and post its most recent
item.

Example: `rss_add https://blog.example.org/feed.xml Example blog`
> Subscribed to **[Example blog](https://blog.example.org/)** (10 items). New items will be posted here.
>
> The most recent item:
>
> **[Release 2.0 is out](https://blog.example.org/2026/12/release-2-0)**  
> After a year of work, version 2.0 brings a new editor, faster sync and many smaller improvements. Here's what changed…  
> *Jane Doe · 2026-12-01 09:30*

Example: errors  
`rss_add https://example.org/page`
> Could not subscribe to https://example.org/page: not an RSS or Atom feed

Other errors are reported the same way, e.g. `only http and https urls are supported`. A feed the room is subscribed to
already is answered with `This room is subscribed to Example blog already.`, a room at `max_feeds` with
`This room is subscribed to 20 feeds, the maximum. Remove one first.`

### rss_remove (Power Level: 50)
Usage: `rss_remove <url or number>`  
Unsubscribe the room from a feed, given by its url or its number in `rss_list`.

Example: `rss_remove 1`
> Unsubscribed from Example blog.

A feed the room isn't subscribed to is answered with `This room isn't subscribed to 3.`

### rss_check (Power Level: 50)
Usage: `rss_check`  
Check the room's feeds now instead of waiting for the next check, post their new items and report how many there were,
and which feeds couldn't be checked.

Example: `rss_check`  
The new items are posted as described in [New items](#new-items), then the result:
> Checked 2 feeds: 3 new items.  
> ⚠️ Other blog: HTTP status 503

Without new items, it reads `Checked 2 feeds: no new items.`, without feeds
``This room isn't subscribed to any feeds. Add one with `rss_add <url> [label]`.``

### rss_list
Usage: `rss_list`  
List the room's feeds, numbered, with a warning for feeds that couldn't be checked the last time.

Example: `rss_list`
> **Feeds of this room** (checked every 5 minutes)  
> 1. [Example blog](https://blog.example.org/): https://blog.example.org/feed.xml  
> 2. [Other blog](https://other.example.org/): https://other.example.org/atom.xml ⚠️ HTTP status 503

## Automatic messages

### New items
With each check, the new items of each feed are posted to the subscribed rooms, the most recent first, without link
previews:
> **[Example blog](https://blog.example.org/)**: 2 new items
>
> **[Release 2.1](https://blog.example.org/2026/12/release-2-1)**  
> A bugfix release, fixing sync with older servers.  
> *Jane Doe · 2026-12-08 10:00*
>
> **[Our roadmap for 2027](https://blog.example.org/2026/12/roadmap-2027)**  
> What we're planning for the next year…  
> *John Doe · 2026-12-05 16:45*

If there are more new items than `max_items`, the message ends with e.g. `*3 older new items not shown*`.

## Configuration
`rss.yaml`, all items are optional:
- `check_interval`: minutes between checks of the feeds, at least 1 (default: 5)
- `power_level`: power level required for `rss_add`, `rss_remove` and `rss_check` (default: 50)
- `max_items`: maximum number of new items posted per feed and check (default: 5)
- `preview_length`: maximum length of an item's preview, in characters (default: 300)
- `max_feeds`: maximum number of feeds per room (default: 20)
- `allow_private_addresses`: allow feeds on loopback, private and other non-public addresses (default: false). Feeds'
  content is posted to the room, so by default the bot refuses urls that would let room moderators read services in
  its own network. Redirects are checked as well.

## External Requirements
- [feedparser](https://pypi.org/project/feedparser/) to read RSS and Atom feeds
