# Plugins
Plugins are written with the plugin interface `smith_api`, see [docs/PLUGINS.md](../docs/PLUGINS.md). The old interface
(`core.plugin.Plugin`) was removed in 1.0.0, together with matrix-nio: plugins still using it are skipped with an error,
see [Moving from the old interface](../docs/PLUGINS.md#moving-from-the-old-interface).

## Included Plugins
Note: automatic loading of plugins can be configured by allow- and denylist in the bot's configuration.  
- `dates`: stores dates and birthdays, posts reminders ([README.md](dates/README.md))
- `echo`: echoes back text following the command. ([README.md](echo/README.md))
- `federation_status`: Checks federation-status of all connected homeservers ([README.md](federation_status/README.md))
- `friendly_frontends`: posts links to privacy-friendly frontends for links to X, YouTube, Instagram and others ([README.md](friendly_frontends/README.md))
- `help`: lists all available plugins. If called with a plugin as parameter, lists all available commands ([README.md](help/README.md))
- `manage_bot`: Various commands to manage the bot interactively. ([README.md](manage_bot/README.md))
- `meter`: Plugin to provide a simple, randomized meter ([README.md](meter/README.md))
- `oracle`: predicts the inevitable future (german, sorry) ([README.md](oracle/README.md))
- `pick`: Pick a random item from a given list of items. ([README.md](pick/README.md))
- `projects`: Register projects, collect ideas for them and vote on the ideas, synced with a repository's issues ([README.md](projects/README.md))
- `quote`: Store conversations as quotes to be displayed later. ([README.md](quote/README.md))
- `roll`: Roll one or more dice. The trigger is 'roll'. ([README.mde](roll/README.md))
- `rss`: Subscribe rooms to RSS and Atom feeds and post their new items. ([README.md](rss/README.md))
- `sample`: Collection of several sample commands showing the plugin interface `smith_api`, also a plugin template. ([README.md](sample/README.md)) Not loaded with the sample configuration, remove it from `plugins.denylist` to try it.
- `spruch`: Posts a random quote by more or less famous persons. (german, sorry) ([README.md](spruch/README.md))
- `translate`: Provide translations of all room-messages via Google Translate ([README.md](translate/README.md))
- `uptimerobot`: Monitor UptimeRobot status pages, post outages and recoveries and an overview of their status. ([README.md](uptimerobot/README.md))
- `uptimerobot`:
  - [aiohttp](https://pypi.org/project/aiohttp/) to query UptimeRobot's status pages
- `wiki`: Lookup keywords in various online encyclopedias. ([README.md](wiki/README.md))
- `wissen`: Post a random or specific entry of the database of useless knowledge. (german, sorry) ([README.md](wissen/README.md))
- `xkcd`: Post an xkcd-comic as image or url. ([README.md](xkcd/README.md))

## Included plugins' 3rd party requirements
Each plugin lists them in its `requirements.txt`. Plugins whose requirements aren't installed are skipped on start.
Until 1.0.0, aiohttp was installed with matrix-nio: it's listed by the plugins using it now.
- `dates`:
  - [dateparser](https://pypi.org/project/dateparser/) to allow for almost arbitrary input format of dates
- `federation_status`:
  - [cryptography](https://pypi.org/project/cryptography/) to read the expiry dates of certificates, also expired ones
  - [dnspython](https://pypi.org/project/dnspython/) to look up the SRV records of homeservers
  - [aiohttp](https://pypi.org/project/aiohttp/) to query the homeservers
- `friendly_frontends`:
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)
  - [aiohttp](https://pypi.org/project/aiohttp/) to check the frontends
- `gamedetails`:
  - [requests](https://pypi.org/project/requests/) to query game databases
  - [howlongtobeatpy](https://pypi.org/project/howlongtobeatpy/) for HowLongToBeat (optional, without it these
    details show n/a)
- `projects`:
  - [aiohttp](https://pypi.org/project/aiohttp/) to query the repositories' APIs
- `rss`:
  - [feedparser](https://pypi.org/project/feedparser/) to read RSS and Atom feeds
  - [aiohttp](https://pypi.org/project/aiohttp/) to fetch them
- `songlinks`:
  - [requests](https://pypi.org/project/requests/) to query musiclink.one
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)
- `translate`:
  - [freetranslate](https://pypi.org/project/freetranslate/) to provide language detection and translation
- `wiki`:
  - [wikipedia](https://pypi.org/project/wikipedia/) to interact with wikipedia
- `xkcd`:
  - [requests](https://pypi.org/project/requests/) to query xkcd's JSON API
- `youtube`:
  - [requests](https://pypi.org/project/requests/) to query YouTube's API
  - [humanize](https://pypi.org/project/humanize/)
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)

## Writing plugins
[docs/PLUGINS.md](../docs/PLUGINS.md) describes the plugin interface, the [sample plugin](sample/sample.py) shows most of
it and serves as a template. Plugins should
- ✔ use [type hints](https://docs.python.org/3/library/typing.html)
- ✔ adhere to [PEP 8](https://www.python.org/dev/peps/pep-0008/) (except for
[maximum-line-length](https://www.python.org/dev/peps/pep-0008/#maximum-line-length) - anything up to 160 is fine by
 me)
- ✔ be formatted with `black -l 160` (See [black](https://pypi.org/project/black/) for details)
- ✔ contain a README.md in their directory for a detailed description about
    - their intended use,
    - usage of commands and
    - additional requirements.
