Plugin: gamedetails
===
Allow manually searching for details of games using the specified trigger.
Posts details from:
- [PCGamingWiki](https://www.pcgamingwiki.com/): link to the game's page, release dates (Windows, Linux) and Steam app ID
- [ProtonDB](https://www.protondb.com/): Proton compatibility tier
- [Steam](https://store.steampowered.com/): price and share of positive user reviews
- [IsThereAnyDeal](https://isthereanydeal.com/) (optional): GOG price, best current deal and all-time low
- [HowLongToBeat](https://howlongtobeat.com/) (optional): playtime for story, extras and completionist
- [Can You Pet the Dog?](https://store.steampowered.com/curator/36690498/): whether (and what) the Steam curator says you can pet in the game
## Commands
 
### gd
 
Usage: `!gd <game title>`  
Search for and post details of the given game title.  
The title has to match a PCGamingWiki page name exactly. Otherwise the bot lists the closest page names to pick from.
 
## Example output

`!gd Anorak's Quest`

```
🎮 Anorak's Quest

🪟 Windows: 14.03.2024
🐧 Linux: via Proton

🎮 Steam: 29,99 €
🛍️ GOG: 29,99 €
🏷️ Best deal: 14,99 € · Steam (-50 %)
📉 All-time low: 11,99 €

🐧 ProtonDB: 🥇Gold
⭐ Steam reviews: 87 % ▰▰▰▰▰▰▰▰▱▱

⏱️ HowLongToBeat
📖 Story: ▰▰▰▱▱▱▱▱▱▱ 22 h
🧭 Extras: ▰▰▰▰▰▰▱▱▱▱ 40 h
💯 100 %: ▰▰▰▰▰▰▰▰▰▰ 71 h

🐕 Pet the dog: You can pet the dog in Anorak's Quest.
```

The title links to the game's PCGamingWiki page, clients are asked not to show a preview of it. Values and bars are
coloured.

`!gd Portal`, a title that isn't a page name
> No exact matches. Try one the following:  
> * Portal 2
> * Portal Stories: Mel
> * Portal Knights

`!gd xyzzyabcdefg`
> No matches found.

If PCGamingWiki can't be searched, the bot answers `Error searching pcgamingwiki for xyzzyabcdefg`, if the game's
details can't be fetched `Error fetching details from pcgamingwiki for Anorak's Quest`.

### proton

Usage: `!proton <game title>`  
Post the title, Linux release and ProtonDB rating of the given game title, as in the details of `gd`. Titles are looked
up like for `gd`, with the same answers if they aren't page names or can't be found.

`!proton Anorak's Quest`
```
🎮 Anorak's Quest

🐧 Linux: via Proton
🐧 ProtonDB: 🥇Gold
```

### deal

Usage: `!deal <game title>`  
Post the title and the prices of the given game title, as in the details of `gd`: Steam and GOG price, best current deal
and all-time low. Without IsThereAnyDeal only the Steam price is filled. Titles are looked up like for `gd`.

`!deal Anorak's Quest`
```
🎮 Anorak's Quest

🎮 Steam: 29,99 €
🛍️ GOG: 29,99 €
🏷️ Best deal: 14,99 € · Steam (-50 %)
📉 All-time low: 11,99 €
```

## Data details

- If PCGamingWiki lists no native Linux release, Linux shows "via Proton" when ProtonDB rates the game Platinum, Gold, Silver or Bronze.
- The Steam price comes from Steam's store API, with IsThereAnyDeal as fallback. Prices are for the German store region (EUR). Without IsThereAnyDeal only the Steam price is filled.
- If a game has several Steam app IDs, the ProtonDB rating of the one with the most reports is used.
- A HowLongToBeat hit is only used if its name is similar enough to the title (similarity of at least 0.75, DLC excluded).
- Values that are not available are shown as `n/a`.

### Can You Pet the Dog?
 
The curator's list (about 1000 entries) is looked up by Steam app ID. Steam offers no search by title, so the plugin reads the whole list (about 20 requests of 50 entries) and keeps it in the plugin data (key `petdog_curator_cache`) for 24 hours. The first `gd` after the cache expired waits for this crawl, which takes a few seconds. If a crawl fails, Steam is left alone for 15 minutes and the old list is used meanwhile. A game without Steam app ID shows "not listed". The crawl is logged at INFO level: why it starts, one line per page with the progress (for example `page 2 read, 100 of 1015 entries (9%)`), and a summary with the number of games and the duration. A failed crawl is logged as a warning with the reason, followed by an INFO line saying whether the old list is kept. Every lookup logs at least one INFO line as well: that the cached list is used (with its age), that the game has no Steam app ID, and whether the game is listed. The curator cache survives a restart of the bot, so after a restart within 24 hours no crawl starts and only these lookup lines appear.
 
### HowLongToBeat
 
HowLongToBeat has no official API. `howlongtobeatpy` follows the unofficial one and can break when the site changes. A failure is logged and the playtimes show `n/a`; everything else is not affected. Without `howlongtobeatpy` installed the playtimes show `n/a` as well.

Each lookup runs in a process of its own with limits of time (15 s of CPU time, 60 s in all) and memory (512 MiB), at most two at the same time.

### Limits

Redirects of the services aren't followed, and answers of more than 1 MB aren't read. What's missing because of that shows `n/a`, the reason is logged, e.g. `status 302, redirects are not followed`.
 
## Configuration
 
This plugin requires configuration in `gamedetails.yaml` (copy `gamedetails.sample.yaml` for a working example):
 
- `room_list`: List of room-id the plugin is allowed to work in (if empty, all rooms are allowed)
- `pcgw_username` and `pcgw_password` (required): PCGamingWiki only allows Cargo queries for signed-in users, and its regular login is a redirect a bot cannot follow. Create a bot password at [Special:BotPasswords](https://www.pcgamingwiki.com/wiki/Special:BotPasswords) with the `cargo` grant. The username is `<account>@<botname>`, the password is the one generated there.
- `enable_itad`: Use IsThereAnyDeal for the GOG price, best deal and all-time low (default: `False`)
- `itad_api_key`: API key for IsThereAnyDeal, needed if `enable_itad` is `True`
```yaml
room_list: []
pcgw_username: "account@botname"
pcgw_password: "generated-bot-password"
enable_itad: True
itad_api_key: "your-itad-api-key"
```
 
## Tests

`plugins/gamedetails/tests/test_gamedetails.py` checks the plugin with a stand-in for all services, without a homeserver:

```
.venv/bin/python plugins/gamedetails/tests/test_gamedetails.py
```

## External Requirements
 
- [requests](https://pypi.org/project/requests/) to query the APIs of PCGamingWiki, ProtonDB, Steam and IsThereAnyDeal, and Steam's curator list
- [howlongtobeatpy](https://pypi.org/project/howlongtobeatpy/) (optional) for the HowLongToBeat playtimes
 