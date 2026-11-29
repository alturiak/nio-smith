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
Usage: `series`  
Display a list of all tracked series.

### episodes
Usage: `episodes`  
Recreate the weekly posting with the current status of tracked episodes.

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


