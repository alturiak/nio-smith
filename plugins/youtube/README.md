Plugin: youtube
===
Watches for youtube links and posts video title, description, thumbnail and other various details.  
If dislikes are enabled, the sample size
(count of likes returnyoutubedislike.com has seen by plugin users compared to total count of likes is being displayed)

## Commands

### youtube

Usage: `!youtube`  
Enable/disable automatic youtube link preview

Example: `!youtube`
> Automatic youtube previews enabled.

Sent again, it answers `Automatic youtube previews disabled.`

## Automatic messages

### Video details
Once enabled, each link to a youtube video (`youtube.com/watch?v=…`, `youtube.com/shorts/…`, `youtu.be/…`) in a message
is answered with the channel, a link to the thumbnail (`-`), the title, the upload date, duration, views, likes and,
if `enable_dislikes` is set, the estimated dislikes, e.g. for `https://youtu.be/dQw4w9WgXcQ`:
> Rick Astley [-](https://i.ytimg.com/vi/dQw4w9WgXcQ/sddefault.jpg) **Rick Astley - Never Gonna Give You Up (Official Video) (4K Remaster)**  
> 📅 Oct 25 2009 | ⌛ 4 minutes | 👀 1.7 billion | 👍 18.6 million | 👎 ~812.3 thousand

The duration of live streams reads `live`, likes hidden by the uploader `❌`.

## Configuration

This plugin requires configuration in `youtube.yaml`:

- `api_key`: mandatory API-Key for youtube - see https://developers.google.com/youtube/v3/getting-started
- `enable_dislikes`: optionally enable displaying dislikes (queries an additional API
  from https://returnyoutubedislike.com/)
- `allowed_rooms`: List of room-id the plugin is allowed to work in (if empty, all rooms are allowed)

## External Requirements

- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
- [requests](https://pypi.org/project/requests/) to query youtube's API
- [humanize](https://pypi.org/project/humanize/) to display various details in human-readable form


