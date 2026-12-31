Plugin: songlinks
===
Once enabled in a room, automatically posts a songlink whenever a link to a supported music platform is detected.  
allowed_domains and patterns "borrowed" from https://github.com/maubot/songwhip.
This plugin currently uses https://musiclink.one/ which requires a free account to obtain an API-key that's good for 300 requests per month.

## Commands

### songlinks

Usage: `!songlinks` (Power Level: 50)  
Enable/disable automatic songlinks

Example: `!songlinks`
> Automatic songlinks enabled.

Sent again, it answers `Automatic songlinks disabled.`

## Automatic messages

### Songlinks
Once enabled, a message containing a link to a supported music platform, e.g.
`https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT`, is answered with a link to the song on musiclink.one, which
links it on all streaming services. Clients don't show a preview of the link:
> Listen on your favorite streaming service: [Rick Astley - Never Gonna Give You Up](https://musiclink.one/…)

When the message is edited within an hour, the songlinks are edited along with it: those for links no longer in the
message are replaced with those for new ones, e.g. when a typo in a link has been corrected, or redacted, songlinks for
further links are posted. Links added to a message without any before are only answered as long as no one else has
posted a message after it. Links in the quoted text of a reply are ignored.

Answers of musiclink.one that redirect elsewhere or have more than 1 MB are ignored, the log names them.

## Configuration

This plugin requires configuration in `songlinks.yaml` (copy `songlinks.sample.yaml` for a working example):

- `allowed_domains`: Mandatory list of allowed domains referencing their respective url-pattern
- `patterns`: Mandatory list of patterns referenced by allowed_domains
- `room_list`: List of room ids the command `songlinks` is offered in (if empty, all rooms)
- `api_key`: API-key to musiclink.one, earlier named `API-key`, which is still read for now

The rooms songlinks are enabled in are kept in `plugins/songlinks/songlinks.json` in the data folder.

## External Requirements

- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
- [requests](https://pypi.org/project/requests/) to query musiclink.one's API
