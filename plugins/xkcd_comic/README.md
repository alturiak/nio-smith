Plugin: xkcd_comic
===
Post an xkcd-comic as image or url: the most recent by default, a specific or a random one, or search them by title.  
If `room_list` is configured, the plugin will check for new comics every hour and post a notification to each room, 
if a new comic is available.  

## Commands

### xkcd
Usage: `!xkcd [id|random|search terms]`  
Post the most recent xkcd-comic, the one with the given id, a random one, or search the comics' titles.

Example: post comic 353  
`!xkcd 353`
> *(the comic as image, with the caption)*  
> [xkcd 353](https://xkcd.com/353/): Python  
> *(spoiler)* I wrote 20 short programs in Python yesterday.  It was wonderful.  Perl, I'm leaving you.  
> [Explanation](https://explainxkcd.com/353)

The alt text, which is shown when hovering over the comic on xkcd.com, is hidden as a spoiler, as it's the punchline
usually. The comic is posted in double resolution if xkcd offers it, which older comics like this one lack. With
`url_only`, if the image can't be fetched, or for interactive comics without an image, the caption is posted on its own.
If there's no such comic, the bot answers `There's no comic 9000, the latest is 3332.`, if the comic can't be fetched
at all `Error fetching comic.`.

Example: search the comics' titles  
`!xkcd python environment`  
Every search term has to begin a word of the title. If one comic matches, or one is titled exactly as searched, it's
posted, if several match, the bot lists the newest ten:  
`!xkcd python`
> *(comic 353)*

`!xkcd space`
> 13 comics found, post one with `!xkcd <id>`:  
> 3310: Rejected Space Mission Profiles  
> 2863: Space Typography  
> 2705: Spacetime Soccer  
> ...  
> and 3 more

If no title matches, the bot answers `No comic found for "zyzzyva".`

## Automatic messages

### New comics
If `room_list` is configured, the bot checks for a new comic every hour. With `notification_only` (the default), it posts
a notification to each of the rooms and reacts to it with 👀:
> New xkcd-Comic: [Python (353)](https://xkcd.com/353/). `!xkcd` or 👀 to display.

Reacting with 👀 within 24 hours posts the comic as `xkcd` does, other reactions are ignored. Without `notification_only`, the new comic is posted right
away.

## Configuration
`xkcd_comic.yaml`:
- `url_only`: if true, do not post an actual image but the url instead (make use of clients' url-preview features) 
  (default: False). Otherwise, and in notifications, clients are asked not to show link previews.
- `notification_only`: if true, posts a notification about a newly released comic, instead of directly posting it 
  (default: True)
- `room_list`: List of rooms to post a notification about a new xkcd-comic to

## External Requirements
- [requests](https://pypi.org/project/requests/) to query xkcd's [JSON API](https://xkcd.com/json.html)
