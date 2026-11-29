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

### rss_remove (Power Level: 50)
Usage: `rss_remove <url or number>`  
Unsubscribe the room from a feed, given by its url or its number in `rss_list`.

### rss_check (Power Level: 50)
Usage: `rss_check`  
Check the room's feeds now instead of waiting for the next check, post their new items and report how many there were,
and which feeds couldn't be checked.

### rss_list
Usage: `rss_list`  
List the room's feeds, numbered, with a warning for feeds that couldn't be checked the last time.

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
