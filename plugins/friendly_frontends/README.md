Plugin: friendly_frontends
===
Once enabled in a room, posts links to the same content on up to three privacy-friendly frontends whenever a link to a
supported service is detected, see [Automatic messages](#automatic-messages).

Common tracking parameters are removed. The bot doesn't contact the service. After posting the links, it checks whether
each frontend is reachable and reacts to its message with `up: <frontend>` or `down: <frontend>`, or with a single
`all up` or `all down` if all frontends have the same status. Only the start page of
each frontend is requested for that, so the frontends don't learn which content was shared. Frontends showing a bot
check or rate limit count as up, only server errors (5xx), timeouts (10 seconds) and failed connections as down.

## Commands

### friendly_frontends
Usage: `friendly_frontends` (Power Level: 50)  
Enable/disable the frontend links for the current room. Disabled by default.

Example: `friendly_frontends`
> Friendly frontends enabled.

Sent again, it answers `Friendly frontends disabled.`

## Automatic messages

### Frontend links
Once enabled, a message containing e.g. `https://x.com/jack/status/20` is answered with:
> **view this post on privacy-friendly frontends:** [nitter.mie.foundation](https://nitter.mie.foundation/jack/status/20) · [nitter.net](https://nitter.net/jack/status/20) · [nitter.kareem.one](https://nitter.kareem.one/jack/status/20)

The bot then reacts to its message with the frontends' availability, e.g. `up: nitter.mie.foundation`,
`down: nitter.net` and `up: nitter.kareem.one`, or just `all up`.

A message with links to several posts is answered with one line per link:
> **view these posts on privacy-friendly frontends:**  
> X (Twitter): [nitter.mie.foundation](https://nitter.mie.foundation/jack/status/20) · [nitter.net](https://nitter.net/jack/status/20) · [nitter.kareem.one](https://nitter.kareem.one/jack/status/20)  
> YouTube: [invidious.tiekoetter.com](https://invidious.tiekoetter.com/watch?v=dQw4w9WgXcQ) · [yt.chocolatemoo53.com](https://yt.chocolatemoo53.com/watch?v=dQw4w9WgXcQ) · [yewtu.be](https://yewtu.be/watch?v=dQw4w9WgXcQ)

## Supported services

| Service     | Default frontends                                                         | Software                                               |
|-------------|---------------------------------------------------------------------------|--------------------------------------------------------|
| X (Twitter) | `nitter.mie.foundation`, `nitter.net`, `nitter.kareem.one`                | [Nitter](https://github.com/zedeus/nitter)             |
| YouTube     | `invidious.tiekoetter.com`, `yt.chocolatemoo53.com`, `yewtu.be`           | [Invidious](https://invidious.io/)                     |
| Instagram   | `kittygram.nadeko.net`, `kittygram.kareem.one`, `kittygram.pussthecat.org` | [Kittygram](https://codeberg.org/irelephant/kittygram) |
| Reddit      | `redlib.zanity.net`, `redlib.reallyaweso.me`, `safereddit.com`            | [Redlib](https://github.com/redlib-org/redlib)         |
| Medium      | `scribe.rawbit.ninja`, `scribe.r4fo.com`                                  | [Scribe](https://sr.ht/~edwardloveall/scribe/)         |
| Imgur       | `rimgo.bloat.cat`, `imgur.artemislena.eu`, `r.opnxng.com`                 | [rimgo](https://codeberg.org/rimgo/rimgo)              |
| Facebook    | none (disabled)                                                           |                                                        |
| LinkedIn    | none (disabled)                                                           |                                                        |
| TikTok      | none (disabled)                                                           |                                                        |

Public instances are run by third parties, may show a bot check first and stop working from time to time.
[LibRedirect's instance list](https://github.com/libredirect/instances) is a good place to find replacements.

## Configuration
Optional configuration in `friendly_frontends.yaml` (see `friendly_frontends.sample.yaml`):
- `room_list`: List of room-ids the plugin is allowed to work in (all rooms by default)
- `frontends`: Per service the `frontend` (a hostname or base url, or a list of up to three of them, `""` disables the
  service) and `service_name`. Only the settings that differ from the defaults have to be listed.
- `allowed_domains`: Additional domains and the service they belong to. The prefixes `www.`, `m.`, `mobile.`, `old.`,
  `new.` and `np.` don't have to be listed.

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) for checking the frontends' availability (already required by the bot)
- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
