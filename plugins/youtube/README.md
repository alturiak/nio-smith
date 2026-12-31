Plugin: youtube
===
Watches for youtube links and posts video title, description, thumbnail and other various details.  
If dislikes are enabled, the sample size
(count of likes returnyoutubedislike.com has seen by plugin users compared to total count of likes is being displayed)

## Commands

### youtube

Usage: `!youtube` (Power Level: 50)  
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

Answers of YouTube and returnyoutubedislike.com that redirect elsewhere or have more than 1 MB are ignored, the log names them.

The duration of live streams reads `live`, likes hidden by the uploader `❌`.

When the message is edited within an hour, the details are edited along with it: those of videos no longer linked are
replaced with those of newly linked ones, e.g. when a typo in a link has been corrected, or redacted, details of further
videos are posted. Videos linked in a message that didn't link any before are only answered as long as no one else has
posted a message after it.

## Configuration

This plugin requires configuration in `youtube.yaml`:

- `api_key`: mandatory API-Key for youtube - see https://developers.google.com/youtube/v3/getting-started
- `enable_dislikes`: optionally enable displaying dislikes (queries an additional API
  from https://returnyoutubedislike.com/)
- `room_list`: List of room ids the command `youtube` is offered in (if empty, all rooms)
- `power_level`: power level required to turn the previews on and off (default: 50)

The rooms previews are enabled in are kept in `plugins/youtube/youtube.json` in the data folder.

## External Requirements

- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
- [requests](https://pypi.org/project/requests/) to query youtube's API
- [humanize](https://pypi.org/project/humanize/) to display various details in human-readable form


