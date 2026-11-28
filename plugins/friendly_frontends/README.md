Plugin: friendly_frontends
===
Once enabled in a room, posts a link to the same content on a privacy-friendly frontend whenever a link to a supported
service is detected.  
The links are only rewritten, the bot does not contact the service or the frontend. Common tracking parameters are removed.

## Commands

### friendly_frontends
Usage: `friendly_frontends` (Power Level: 50)  
Enable/disable the frontend links for the current room. Disabled by default.

## Supported services

| Service     | Default frontend           | Software                                           |
|-------------|----------------------------|----------------------------------------------------|
| X (Twitter) | `nitter.mie.foundation`    | [Nitter](https://github.com/zedeus/nitter)         |
| YouTube     | `invidious.tiekoetter.com` | [Invidious](https://invidious.io/)                 |
| Instagram   | `kg.meowing.de`            | [Kittygram](https://codeberg.org/irelephant/kittygram) |
| Reddit      | `redlib.zanity.net`        | [Redlib](https://github.com/redlib-org/redlib)     |
| Medium      | `scribe.rawbit.ninja`      | [Scribe](https://sr.ht/~edwardloveall/scribe/)     |
| Imgur       | `imgur.nerdvpn.de`         | [rimgo](https://codeberg.org/rimgo/rimgo)          |
| Facebook    | none (disabled)            |                                                    |
| LinkedIn    | none (disabled)            |                                                    |
| TikTok      | none (disabled)            |                                                    |

Public instances are run by third parties, may show a bot check first and stop working from time to time.
[LibRedirect's instance list](https://github.com/libredirect/instances) is a good place to find replacements.

## Configuration
Optional configuration in `friendly_frontends.yaml` (see `friendly_frontends.sample.yaml`):
- `room_list`: List of room-ids the plugin is allowed to work in (all rooms by default)
- `frontends`: Per service the `frontend` (hostname or base url, `""` disables the service) and `service_name`. Only
  the settings that differ from the defaults have to be listed.
- `allowed_domains`: Additional domains and the service they belong to. The prefixes `www.`, `m.`, `mobile.`, `old.`,
  `new.` and `np.` don't have to be listed.

## External Requirements
- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
