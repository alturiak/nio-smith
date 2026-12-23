# Plugins
Plugins are written with the plugin interface `smith_api`, see [docs/PLUGINS.md](../docs/PLUGINS.md). The old interface
(`core.plugin.Plugin`) was removed in 1.0.0, together with matrix-nio: plugins still using it are skipped with an error,
see [Moving from the old interface](../docs/PLUGINS.md#moving-from-the-old-interface).

## Table of contents
- [Included plugins](#included-plugins)
  - [Included plugins' 3rd party requirements](#included-plugins-3rd-party-requirements)
- [Installing other plugins](#installing-other-plugins)
- [Setup](#setup): configuring the included plugins and installing others with
  - the [Docker image](#docker-image)
  - the [Debian package](#debian-package)
  - [NixOS](#nixos)
  - the bot [running from source](#running-from-source)
- [Writing plugins](#writing-plugins)

## Included plugins
All of them are loaded, except `sample`, unless `plugins.allowlist` in `config.yaml` names those to load, or
`plugins.denylist` those not to load. Some have to be configured first, see their READMEs, and [Setup](#setup) for where
their configuration belongs.
- `dates`: stores dates and birthdays, posts reminders ([README.md](dates/README.md))
- `echo`: echoes back text following the command. ([README.md](echo/README.md))
- `federation_status`: Checks federation-status of all connected homeservers ([README.md](federation_status/README.md))
- `friendly_frontends`: posts links to privacy-friendly frontends for links to X, YouTube, Instagram and others ([README.md](friendly_frontends/README.md))
- `gamedetails`: searches for details of games: prices, reviews, compatibility with Proton, playing time ([README.md](gamedetails/README.md))
- `help`: lists all available plugins. If called with a plugin as parameter, lists all available commands ([README.md](help/README.md))
- `manage_bot`: Various commands to manage the bot interactively. ([README.md](manage_bot/README.md))
- `meter`: Plugin to provide a simple, randomized meter ([README.md](meter/README.md))
- `oracle`: predicts the inevitable future (german, sorry) ([README.md](oracle/README.md))
- `pick`: Pick a random item from a given list of items. ([README.md](pick/README.md))
- `projects`: Register projects, collect ideas for them and vote on the ideas, synced with a repository's issues ([README.md](projects/README.md))
- `quote`: Store conversations as quotes to be displayed later. ([README.md](quote/README.md))
- `roll`: Roll one or more dice. The trigger is 'roll'. ([README.md](roll/README.md))
- `rss`: Subscribe rooms to RSS and Atom feeds and post their new items. ([README.md](rss/README.md))
- `sample`: Collection of several sample commands showing the plugin interface `smith_api`, also a plugin template. ([README.md](sample/README.md)) Only loaded if `plugins.allowlist` names it and `plugins.denylist` doesn't.
- `songlinks`: posts links to other music platforms for links to one of them ([README.md](songlinks/README.md))
- `spruch`: Posts a random quote by more or less famous persons. (german, sorry) ([README.md](spruch/README.md))
- `translate`: Provide translations of all room-messages via Google Translate ([README.md](translate/README.md))
- `uptimerobot`: Monitor UptimeRobot status pages, post outages and recoveries and an overview of their status. ([README.md](uptimerobot/README.md))
- `wiki`: Lookup keywords in various online encyclopedias. ([README.md](wiki/README.md))
- `wissen`: Post a random or specific entry of the database of useless knowledge. (german, sorry) ([README.md](wissen/README.md))
- `xkcd`: Post an xkcd-comic as image or url. ([README.md](xkcd/README.md))
- `youtube`: posts title, description, thumbnail and other details of linked YouTube videos ([README.md](youtube/README.md))

### Included plugins' 3rd party requirements
Each plugin lists them in its `requirements.txt`. Plugins whose requirements aren't installed are skipped on start.
The Docker image, the Debian package and the Nix flake contain or install all of them. aiohttp is required by the bot as
well.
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
- `uptimerobot`:
  - [aiohttp](https://pypi.org/project/aiohttp/) to query UptimeRobot's status pages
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

How to have the bot load the folder is described in [Setup](#setup).

## Setup
Where plugins, their configuration and their data belong depends on how the bot is [set up](../docs/SETUP.md). Each
included plugin that can be configured has a sample, `<name>.sample.yaml`.

| | other plugins | configuration | data |
|---|---|---|---|
| [Docker image](#docker-image) | `/plugins` | `/config/plugins/<name>/<name>.yaml` | `/data/plugins/<name>/` |
| [Debian package](#debian-package) | `/opt/nio-smith-plugins` | `/etc/nio-smith/plugins/<name>/<name>.yaml` | `/var/lib/nio-smith/plugins/<name>/` |
| [NixOS](#nixos) | `services.nio-smith.pluginDirs`, e.g. `/opt/nio-smith-plugins` | `/etc/nio-smith/plugins/<name>/<name>.yaml` | `/var/lib/nio-smith/plugins/<name>/` |
| [Running from source](#running-from-source) | any folder, e.g. `~/my-plugins` | `plugins/<name>/<name>.yaml` next to `config.yaml` | `plugins/<name>/` in the working directory |

The folders of other plugins for Docker and Debian are examples, any other works as well if the bot's user can read it.

### Docker image
How to set up the bot itself: [SETUP.md](../docs/SETUP.md#docker-image).

**Included plugins** have all they require in the image. To configure one, copy its sample into the folder mounted to
`/config`, edit it and restart the bot, e.g. for `rss`:
```
mkdir -p config/plugins/rss
docker run --rm code.pack.rocks/alturiak/nio-smith:1 cat /app/plugins/rss/rss.sample.yaml > config/plugins/rss/rss.yaml
docker restart nio-smith
```

**Other plugins** without requirements of their own, or only those of the included plugins, just need their folder
mounted:
```
docker run ... -v ./my-plugins:/plugins:ro -e NIO_SMITH_PLUGIN_DIRS=/plugins code.pack.rocks/alturiak/nio-smith:1
```
For plugins with further requirements, build an image of your own with this `Dockerfile` next to `my-plugins`
(`docker build --pull -t my-nio-smith .`), and run it instead:
```
FROM code.pack.rocks/alturiak/nio-smith:1
USER root
COPY my-plugins/ /plugins/
RUN find /plugins -name requirements.txt -exec pip install --no-cache-dir -r {} \;
USER nio-smith
ENV NIO_SMITH_PLUGIN_DIRS=/plugins
```

**Upgrading** the image upgrades the included plugins. Build an image of your own again with each upgrade of the bot.

### Debian package
How to set up the bot itself: [SETUP.md](../docs/SETUP.md#debian-package).

**Included plugins** have all they require installed with the package. To configure one, copy its sample from
`/usr/share/doc/nio-smith/examples/plugins`, edit it and restart the bot, e.g. for `rss`, as root:
```
mkdir -p /etc/nio-smith/plugins/rss
cp /usr/share/doc/nio-smith/examples/plugins/rss/rss.sample.yaml /etc/nio-smith/plugins/rss/rss.yaml
chown root:nio-smith /etc/nio-smith/plugins/rss/rss.yaml
chmod 640 /etc/nio-smith/plugins/rss/rss.yaml
systemctl restart nio-smith
```

**Other plugins** belong in a folder like `/opt/nio-smith-plugins` (the service can't read `/home`). Name it with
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
and add it with `systemctl edit nio-smith`: `Environment=PYTHONPATH=/opt/nio-smith-plugins/.packages`. Packages in this
folder take precedence over Debian's, also for the bot: only install what the plugin needs there.

Then restart the bot: `systemctl restart nio-smith`.

**Upgrading** the package upgrades the included plugins. After upgrading Debian to a release with a newer Python, install
the packages in `.packages` again.

### NixOS
How to set up the bot itself: [SETUP.md](../docs/SETUP.md#nixos).

**Included plugins** have all they require installed with the package. To configure one, copy its sample, edit it and
restart the bot, e.g. for `rss`, as root:
```
install -d -m 750 -g nio-smith /etc/nio-smith/plugins /etc/nio-smith/plugins/rss
install -m 640 -g nio-smith /run/current-system/sw/share/nio-smith/plugins/rss/rss.sample.yaml /etc/nio-smith/plugins/rss/rss.yaml
systemctl restart nio-smith
```

**Other plugins** belong in a folder like `/opt/nio-smith-plugins` (the service can't read `/home`). Name it in the NixOS
configuration, together with the Python packages they need and the bot doesn't depend on, by their names in nixpkgs:
```nix
services.nio-smith = {
  pluginDirs = [ "/opt/nio-smith-plugins" ];
  extraPythonPackages = ps: [ ps.tabulate ];
};
```

**Upgrading** the bot upgrades the included plugins.

### Running from source
How to set up the bot itself: [SETUP.md](../docs/SETUP.md#running-from-source).

**Included plugins** need their requirements installed into the bot's virtual environment, those of all of them with:
```
find plugins -name requirements.txt -exec pip install -r {} \;
```
To configure one, copy its sample, edit it and restart the bot, e.g. for `rss`:
```
cp plugins/rss/rss.sample.yaml plugins/rss/rss.yaml
```

**Other plugins:** install their requirements into the same environment, and name their folder when starting the bot, or
in the environment variable `NIO_SMITH_PLUGIN_DIRS` (several are separated by `:`):
```
pip install -r ~/my-plugins/portal/requirements.txt
python main.py --plugin-dir ~/my-plugins
```

**Upgrading** the bot upgrades the included plugins. Install the requirements of all plugins again, as they may have
changed.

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
