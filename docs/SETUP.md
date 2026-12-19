Setup
===

## Clone the repository
Clone the repository to a path of your choice, e.g. `nio-smith`:
If you're looking for a more stable experience, it's recommended to check out the latest tag:
```
mkdir nio-smith
git clone --branch v0.1.0 https://code.pack.rocks/alturiak/nio-smith.git nio-smith
```

If you really want the latest development commits, e.g. to submit PRs, check out HEAD:
```
mkdir nio-smith
git clone https://code.pack.rocks/alturiak/nio-smith.git nio-smith
```
## Dependencies

### Install Python dependencies

Change to the folder created earlier:
```
cd nio-smith
```

Create and activate a virtual environment with Python 3.13 or later, e.g. with `apt install python3-venv` on
Debian/Ubuntu:

```
python3 -m venv env
source env/bin/activate
```

Install python dependencies:

```
pip install -r requirements.txt
```

To install all plugin requirements (specified in each plugin's `requirements.txt`), you may optionally run:
```
find plugins -name requirements.txt -exec pip install -r {} \;
```

## Configuration

Copy the sample configuration file to a new `config.yaml` file.

```
cp sample.config.yaml config.yaml
```

Edit the config file. The `matrix` section must be modified at least.

### Recovery key

With encryption enabled, the bot backs up its keys on the homeserver (`matrix.key_backup`), encrypted with a recovery
key, which it creates on its first start, logs once and saves in its store as `recovery_key`:
```
core.keybackup [WARNING] Created the recovery key of @bot:example.org: EsTc ... - with it, the bot's keys can be restored from its key backup, keeping its identity and its encrypted history if its store is lost. ...
```
Keep a copy outside the store, e.g. in a password manager. If the store is lost, set it as `matrix.recovery_key`: the
bot restores its cross-signing keys from secret storage with it, so that users don't have to verify it again, and keeps
using its backup instead of replacing it. Its room keys aren't restored yet: future versions of nio-smith, built on
matrix-rust-sdk, restore them from the backup with the recovery key, keeping the bot's encrypted history.

## Running

Change to the bots directory if you haven't already:
```
cd nio-smith
```

Make sure to source your python environment if you haven't already:

```
source env/bin/activate
```

Then simply run the bot with:

```
python main.py
```

By default, the bot will run with the config file at `./config.yaml` and load all plugins from the `plugins`-directory
next to `main.py`. You may optionally specify a different config-file, and further folders of plugins, which are searched
after `plugins` in the order given:
```
python main.py [configfile [plugins_directory]] [--plugin-dir <folder> ...] [--config-dir <folder>] [--data-dir <folder>]
```
e.g.
```
python main.py myconfig.yaml --plugin-dir ~/myplugins
```

Instead of `--plugin-dir`, the further folders may be set in the environment variable `NIO_SMITH_PLUGIN_DIRS`, separated
by `:`. Each plugin is a subfolder with a file of the same name, e.g. `~/myplugins/portal/portal.py`, imported as
`plugins.portal.portal`. If plugins of the same name are found in several folders, the first one is loaded.

### Configuration and data folders

The bot keeps its files in two places apart from its code, both the working directory by default:

- the configuration folder, set by `--config-dir` or `NIO_SMITH_CONFIG_DIR`: `config.yaml` and the plugins'
  configuration, `plugins/<name>/<name>.yaml`. The bot never writes there, it may be read-only. A configuration file given
  as the first argument sets it to its own folder.
- the data folder, set by `--data-dir` or `NIO_SMITH_DATA_DIR`: the store and the log file (relative paths in
  `config.yaml` are resolved against it), and `plugins/<name>/` with the plugins' data, the state of their dynamic
  commands, hooks and timers, and other files they write.

A plugin's configuration and data are found by its name, whichever plugin folder its code is in. If they aren't found in
these folders but where they were before, in `plugins/<name>/` in the working directory or next to the plugin's code,
they're read from there, with a warning naming where they belong: move them there. Data is written to the data folder.

This allows running the bot in a container, with its code in the image and its configuration and data in volumes, e.g.
`-v ./config:/config:ro -v ./data:/data` with `NIO_SMITH_CONFIG_DIR=/config` and `NIO_SMITH_DATA_DIR=/data`, and
`-v ./plugins:/plugins:ro` with `NIO_SMITH_PLUGIN_DIRS=/plugins` for plugins that aren't bundled. Plugins writing files
next to their code themselves don't work with a read-only plugin folder.

## Upgrading
If you've checked out a tag in step 1, switch to the latest tag.
```
git fetch
git checkout v0.1.0
```

If you've checked out HEAD, just do
```
git pull
```

In case of changed requirements, repeat "Install Python dependencies".

Proceed with "Running" as usual.

### Upgrade paths
The bot and its plugins convert their data and state when a new version first reads them, but conversions from very old
formats are dropped after a while. Coming from an older release, run each release listed on your way at least once,
starting the bot until it has logged in, before moving on to the next one:

- **From v0.0.1:** run [v0.0.2](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.2), then
  [v0.0.11](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.11). v0.0.2 converts the plugins' pickle files
  (`plugins/<name>.pkl`) to json, v0.0.11 moves them to `plugins/<name>/`. Later releases read neither.
- **From v0.0.2 to v0.0.10:** run [v0.0.11](https://code.pack.rocks/alturiak/nio-smith/releases/tag/v0.0.11), the last
  release converting plugin data from before v0.0.3 (`plugins/<name>/<name>.pkl`, `plugins/<name>.json`) to
  `plugins/<name>/<name>.json` (see [BREAKING.md](BREAKING.md#plugin-data-from-before-v003)).
- **From v0.0.11 or later:** upgrade directly. The current release converts everything since, e.g. the data of dates and
  quote (v0.0.14) and the plugins' state of the old plugin interface (v0.1.0).

Back up the bot's store and the plugins' data (`plugins/<name>/` in the data folder) before upgrading: earlier versions
can't read converted data, see [BREAKING.md](BREAKING.md) for what each release changes.