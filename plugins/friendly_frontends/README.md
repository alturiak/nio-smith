Plugin: friendly_frontends
===
Once enabled in a room, posts links to the same content on up to three privacy-friendly frontends whenever a link to a
supported service is detected, see [Automatic messages](#automatic-messages).

Common tracking parameters are removed. The bot doesn't contact the service. The links are posted right away, with the
placeholder `xxx ms` behind each frontend. The bot then measures the frontends' latencies and edits its message to show
them. Frontends that haven't responded within a second are shown as `SLOW`. Once all of them have responded, or 10
seconds have passed, the message is edited again to show their response time in seconds, or `DOWN`. The latencies are as
wide as the placeholder, so the links don't move. They are measured from the bot's host, as the time it takes to answer
the request of the linked content, including setting up the connection. So the frontends learn which content was shared
in the room, from the bot's host. Frontends showing a bot check or rate limit count as up, server errors (5xx), status 451
(unavailable for legal reasons) and failed connections as down. So do frontends that can't show the content: answering
with status 404 or 410, or with an error page like redlib's "Reddit blocked this request (403 Forbidden)", and those
answering with a page that isn't one of the frontend's software, e.g. generated text from a tarpit for bots: each page of
Nitter, Invidious, Kittygram, Redlib, Scribe and rimgo contains a marker, usually the software's name. The start page
of each frontend is requested at the same time, those saying in their title or description that they are offline or
suspended, e.g. "nitter.net is offline.", count as down, too. Notices only contained in the text of the page aren't
detected.

## Commands

### friendly_frontends
Usage: `!friendly_frontends` (Power Level: 50)  
Enable/disable the frontend links for the current room. Disabled by default.

Example: `!friendly_frontends`
> Friendly frontends enabled.

Sent again, it answers `Friendly frontends disabled.`

## Automatic messages

### Frontend links
Once enabled, a message containing e.g. `https://x.com/jack/status/20` is answered with:
> 🥷 [nitter.tiekoetter.is](https://nitter.tiekoetter.is/jack/status/20) `xxx ms` · [nitter.click](https://nitter.click/jack/status/20) `xxx ms` · [nitter.mie.foundation](https://nitter.mie.foundation/jack/status/20) `xxx ms`

Once the latencies are measured, after a second at most, the message is edited (`SLOW` becomes e.g. `1.2 s` or `DOWN` later):
> 🥷 [nitter.tiekoetter.is](https://nitter.tiekoetter.is/jack/status/20) ` 20 ms` · [nitter.click](https://nitter.click/jack/status/20) `120 ms` · [nitter.mie.foundation](https://nitter.mie.foundation/jack/status/20) ` SLOW `

A message with links to several posts is answered with one line per link, edited the same way:
> 🥷  
> X (Twitter): [nitter.tiekoetter.is](https://nitter.tiekoetter.is/jack/status/20) `xxx ms` · [nitter.click](https://nitter.click/jack/status/20) `xxx ms` · [nitter.mie.foundation](https://nitter.mie.foundation/jack/status/20) `xxx ms`  
> YouTube: [invidious.tiekoetter.com](https://invidious.tiekoetter.com/watch?v=dQw4w9WgXcQ) `xxx ms` · [yewtu.be](https://yewtu.be/watch?v=dQw4w9WgXcQ) `xxx ms` · [inv.nadeko.net](https://inv.nadeko.net/watch?v=dQw4w9WgXcQ) `xxx ms`

### Edits
When the message is edited within an hour, the links are edited along with it, and the latencies measured again: if the
links have been corrected, for example. If the edit removes all links, the bot redacts its message. If it adds the first
ones, they're posted like for a new message, as long as no one else has posted a message after it.

### Explanation
The first reaction to one of these messages is answered with a brief explanation, linking the configured `doc_url`, or
this README by default. Reactions to messages after which another message has been posted to the room are ignored:
> 🥷 The same content on privacy-friendly frontends, with their response times. [More information](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/plugins/friendly_frontends/README.md)

## Supported services

| Service     | Default frontends                                                       | Software                                               |
|-------------|-------------------------------------------------------------------------|--------------------------------------------------------|
| X (Twitter) | `nitter.tiekoetter.is`, `nitter.click`, `nitter.mie.foundation`         | [Nitter](https://github.com/zedeus/nitter)             |
| YouTube     | `invidious.tiekoetter.com`, `yewtu.be`, `inv.nadeko.net`                | [Invidious](https://invidious.io/)                     |
| Instagram   | `kg.meowing.de`, `kittygram.pussthecat.org`, `kittygram.nadeko.net`     | [Kittygram](https://codeberg.org/irelephant/kittygram) |
| Reddit      | `redlib.hbubli.cc`, `redlib.zanity.net`, `redlib.utilibre.org`          | [Redlib](https://github.com/redlib-org/redlib)         |
| Medium      | `scribe.rawbit.ninja`, `scribe.r4fo.com`                                | [Scribe](https://sr.ht/~edwardloveall/scribe/)         |
| Imgur       | `rimgo.aketawi.space`, `anaimg.starbeamrainbowlabs.com`, `r.opnxng.com` | [rimgo](https://codeberg.org/rimgo/rimgo)              |
| Facebook    | none (disabled)                                                         |                                                        |
| LinkedIn    | none (disabled)                                                         |                                                        |
| TikTok      | none (disabled)                                                         |                                                        |

Public instances are run by third parties, may show a bot check first and stop working from time to time.
[LibRedirect's instance list](https://github.com/libredirect/instances) is a good place to find replacements.

## Configuration
Optional configuration in `friendly_frontends.yaml` (see `friendly_frontends.sample.yaml`):
- `room_list`: List of room-ids the plugin is allowed to work in (all rooms by default)
- `frontends`: Per service the `frontend` (a hostname or base url, or a list of up to three of them, `""` disables the
  service), `service_name` and `marker`, text each page of the frontends' software contains (`""` turns this check off,
  e.g. for frontends running other software than the default ones). Only the settings that differ from the defaults
  have to be listed.
- `allowed_domains`: Additional domains and the service they belong to. The prefixes `www.`, `m.`, `mobile.`, `old.`,
  `new.` and `np.` don't have to be listed.
- `doc_url`: Link to the documentation, used in the explanation and by `help`

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) for measuring the frontends' latencies (already required by the bot)
- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
