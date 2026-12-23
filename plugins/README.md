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
  - [aiohttp](https://pypi.org/project/aiohttp/) to query Google Translate
- `wiki`:
  - [aiohttp](https://pypi.org/project/aiohttp/) to query wikipedia's API
- `xkcd`:
  - [requests](https://pypi.org/project/requests/) to query xkcd's JSON API
- `youtube`:
  - [requests](https://pypi.org/project/requests/) to query YouTube's API
  - [humanize](https://pypi.org/project/humanize/)
  - [yarl](https://pypi.org/project/yarl/)
  - [urlextract](https://pypi.org/project/urlextract/)

## Installing other plugins
Plugins that aren't included belong in a folder of their own, not in the bot's `plugins` folder, so that upgrading the
bot doesn't affect them. Each plugin is a subfolder with a file of the same name, e.g. `my-plugins/portal/portal.py`, and
may be a git repository of its own: `git clone <repository> my-plugins/portal`. Included plugins come first: another
plugin of the same name isn't loaded.

Plugins run with all of the bot's rights and can read its messages and keys: only install those you trust. Restart the
bot after adding or changing one. Its log lists the plugins it has loaded, and says why it skipped one, e.g. as a
requirement is missing. If you use `plugins.allowlist`, add the plugin to it.

| | plugins | their configuration | their data |
|---|---|---|---|
| git clone | any folder, e.g. `~/my-plugins` | `plugins/<name>/<name>.yaml` next to `config.yaml` | `plugins/<name>/` in the working directory |
| Docker, Podman | `/plugins` | `/config/plugins/<name>/<name>.yaml` | `/data/plugins/<name>/` |
| Debian package | `/opt/nio-smith-plugins` | `/etc/nio-smith/plugins/<name>/<name>.yaml` | `/var/lib/nio-smith/plugins/<name>/` |

The folders for Docker and Debian are examples, any other works as well if the bot's user can read it.

### git clone
Install the plugins' requirements into the bot's virtual environment, and name the folder when starting the bot, or in
the environment variable `NIO_SMITH_PLUGIN_DIRS` (several are separated by `:`):
```
pip install -r ~/my-plugins/portal/requirements.txt
python main.py --plugin-dir ~/my-plugins
```

### Docker and Podman
Plugins without requirements of their own, or only those of the included plugins, just need their folder mounted:
```
docker run ... -v ./my-plugins:/plugins:ro -e NIO_SMITH_PLUGIN_DIRS=/plugins code.pack.rocks/alturiak/nio-smith:1
```
For plugins with further requirements, build an image of your own with this `Dockerfile` next to `my-plugins`, and build
it again with each upgrade of the bot (`docker build --pull -t my-nio-smith .`):
```
FROM code.pack.rocks/alturiak/nio-smith:1
USER root
COPY my-plugins/ /plugins/
RUN find /plugins -name requirements.txt -exec pip install --no-cache-dir -r {} \;
USER nio-smith
ENV NIO_SMITH_PLUGIN_DIRS=/plugins
```

### Debian package
Put the plugins into `/opt/nio-smith-plugins` (the service can't read `/home`), and name the folder with
`systemctl edit nio-smith`:
```
[Service]
Environment=NIO_SMITH_PLUGIN_DIRS=/opt/nio-smith-plugins
```
If a plugin needs a Python package the bot doesn't depend on, install Debian's, e.g. `apt install python3-tabulate`.
For those Debian doesn't have, or only in a version that's too old, install them with pip (`apt install python3-pip`)
into a folder next to the plugins:
```
pip install --target /opt/nio-smith-plugins/.packages -r /opt/nio-smith-plugins/portal/requirements.txt
```
and add it with `systemctl edit nio-smith`: `Environment=PYTHONPATH=/opt/nio-smith-plugins/.packages`. Do that again after
upgrading Debian to a release with a newer Python. Packages in this folder take precedence over Debian's, also for the bot:
only install what the plugin needs there.

Then restart the bot: `systemctl restart nio-smith`.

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
