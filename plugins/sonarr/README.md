Plugin: sonarr
===
**Deprecated:** this plugin is no longer developed and will be removed in a future release. It keeps working until
then, and logs a warning when it's loaded.

Provides commands to query sonarr's V3 API. Posts expected episodes for the coming week and keeps posting updated with
the current status.  
Optionally posts changes to tracked series, e.g. information about a new season or state of the series 
(Continuing/Ended).  

## Commands

### series
Usage: `!series`  
Display a list of all tracked series.

Example: `!series`
> | **Title**                                              | **Seasons** | **Episodes on Disk** | **Size**  | **Status** | **Rating** |
> |--------------------------------------------------------|-------------|----------------------|-----------|------------|------------|
> | [The Expanse](https://www.imdb.com/title/tt3230854)    | 6           | 62                   | 152.3 GiB | ended      | 8.5        |
> | [Severance](https://www.imdb.com/title/tt11280740)     | 2           | 19                   | 48.7 GiB  | continuing | 8.7        |

The titles link to the series on IMDb. If sonarr can't be reached, the bot answers `Error retrieving series.`

### episodes
Usage: `!episodes`  
Recreate the weekly posting with the current status of tracked episodes, see [Episodes of the week](#episodes-of-the-week).
If sonarr can't be reached, the bot answers `Error retrieving episodes.`

## Automatic messages

### Episodes of the week
Once a week, the bot posts the episodes expected this week, grouped by day, the current day in orange. Downloaded
episodes are marked ✅ (green), missing episodes whose air date has passed ❌ (red), upcoming ones ⌛️:
> #### Episodes expected this week
> **Monday**  
> ✅ The Expanse S06E01 Strange Dogs  
> ✅ Severance S02E03 Who Is Alive?  
> **Wednesday**  
> ❌ Andor S02E04 Harvest  
> ⌛️Slow Horses S05E02 Wrong Number  
> **Friday**  
> ⌛️The Bear S04E01 Tomorrow

Every 5 minutes, the message is edited to show the current status of the episodes. A week without episodes reads
`such empty, much nothing.  very sad.`

### Changes to series
With `series_tracking`, the bot posts changes to the tracked series once a day, e.g.:
> - Added [Slow Horses](https://www.imdb.com/title/tt5875444)
> - Changed [Severance](https://www.imdb.com/title/tt11280740):
>   - status: upcoming ➡ continuing
>   - Season 2:
>     - episodeFileCount: 17 📈 19
>     - sizeOnDisk: 44.1 GiB 📈 48.7 GiB
> - Removed [Old Show](https://www.imdb.com/title/tt0000001)

## Configuration
This plugin requires configuration in `sonarr.yaml`:  
- `room_id`: mandatory room the plugin is active in (allowing commands and posting series information), a single room
  id such as `"!abc:example.org"`. The plugin isn't loaded if it's missing or lists several rooms. The commands are
  only available in this room and nothing is posted anywhere else.
- `api_base`: mandatory url of sonarr's API, e.g. `http://localhost:8989/api/v3`
- `api_key`: mandatory api key to use for connecting to sonarr's api, as configured via Settings -> API Key. It's sent
  in the `X-Api-Key` header, so it doesn't show up in URLs or error messages.
- `series_tracking`: optional, defaults to `True`: post changes to the series tracked by sonarr once a day. With
  `False`, only the weekly episode list is posted.  
- `tls_verify`: Verify TLS-Certificates when connecting to the API (you might want to run the bot
  with `PYTHONWARNINGS="ignore:Unverified HTTPS request"` to suppress the warnings)

## Confidentiality
The bot only posts to encrypted rooms if it has encryption enabled (`matrix.enable_encryption`), so the data isn't
sent to an encrypted room in plain text. Messages are not written to the bot's log if posting them fails.

## External Requirements
  - [requests](https://pypi.org/project/requests/) to query sonarr's API
  - [humanize](https://pypi.org/project/humanize/)
  - [python-dateutil](https://pypi.org/project/python-dateutil/)


