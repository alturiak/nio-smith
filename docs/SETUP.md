Setup
===

## Clone the repository
Clone the repository to a path of your choice, e.g. `nio-smith`:
If you're looking for a more stable experience, it's recommended to check out the latest tag:
```
mkdir nio-smith
git clone --branch v0.0.13 https://code.pack.rocks/alturiak/nio-smith.git nio-smith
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
python main.py [configfile [plugins_directory]] [--plugin-dir <folder> ...]
```
e.g.
```
python main.py myconfig.yaml --plugin-dir ~/myplugins
```

Instead of `--plugin-dir`, the further folders may be set in the environment variable `NIO_SMITH_PLUGIN_DIRS`, separated
by `:`. Each plugin is a subfolder with a file of the same name, e.g. `~/myplugins/portal/portal.py`, imported as
`plugins.portal.portal`. If plugins of the same name are found in several folders, the first one is loaded. The
configuration and data of plugins are read from `plugins/<name>/` in the bot's working directory, wherever their code is.

## Upgrading
If you've checked out a tag in step 1, switch to the latest tag.
```
git fetch
git checkout v0.0.13
```

If you've checked out HEAD, just do
```
git pull
```

In case of changed requirements, repeat "Install Python dependencies".

Proceed with "Running" as usual.