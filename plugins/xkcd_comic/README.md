Plugin: xkcd_comic
===
Post an xkcd-comic as image or url. Use the most recent by default, or a specific one if an ID is given.  
If `room_list` is configured, the plugin will check for new comics every hour and post a notification to each room, 
if a new comic is available.  

## Commands

### xkcd
Usage: `!xkcd [id]`  
Post the most recent xkcd-comic. If id is given, post the specified one.

Example: post comic 353  
`!xkcd 353`
> *(the comic as image, with the caption)*  
> xkcd 353:  Python  
> I wrote 20 short programs in Python yesterday.  It was wonderful.  Perl, I'm leaving you.  
> Explanation: https://explainxkcd.com/353

The comic is posted in double resolution if xkcd offers it, which older comics like this one lack. With `url_only`, or
if the image can't be fetched, no image is posted and `xkcd 353` links to the comic (`[xkcd 353](https://xkcd.com/353/)`).
If there's no such comic, the bot answers `There's no comic 9000, the latest is 3332.`, if the comic can't be fetched
at all `Error fetching comic.`, an invalid id with ``Too many arguments or malformed id - Usage: `!xkcd [id]` ``.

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
