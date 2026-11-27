Plugin: gamedetails
===
Allow manually searching for details of games using the specified trigger.
Displays links to and details from:
- [pcgamingwiki](https://www.pcgamingwiki.com/)

## Commands

### gd

Usage: `gd <game title>`  
Search for and post details of the given game title.

## Configuration

This plugin requires configuration in `gamedetails.yaml` (copy `gamedetails.sample.yaml` for a working example):

- `room_list`: List of room-id the plugin is allowed to work in (if empty, all rooms are allowed)

## External Requirements

- [yarl](https://pypi.org/project/yarl/) for the `URL`-object
- [urlextract](https://pypi.org/project/urlextract/) for extracting valid URLs from messages
- [requests](https://pypi.org/project/requests/) to query song.link's API
