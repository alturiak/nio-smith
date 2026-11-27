Plugin: gamedetails
===
Allow manually searching for details of games using the specified trigger.
Posts a card with details from:
- [PCGamingWiki](https://www.pcgamingwiki.com/): link to the game's page, release dates (Windows, Linux) and Steam app ID
- [ProtonDB](https://www.protondb.com/): Proton compatibility tier
- [Steam](https://store.steampowered.com/): price and share of positive user reviews
- [IsThereAnyDeal](https://isthereanydeal.com/) (optional): GOG price, best current deal and all-time low
- [HowLongToBeat](https://howlongtobeat.com/) (optional): playtime for story, extras and completionist
- [Can You Pet the Dog?](https://store.steampowered.com/curator/36690498/): whether (and what) the Steam curator says you can pet in the game
## Commands
 
### gd
 
Usage: `gd <game title>`  
Search for and post details of the given game title.  
The title has to match a PCGamingWiki page name exactly. Otherwise the bot lists the closest page names to pick from.
 
## The card
 
The answer is a single HTML message in six blocks of lines, written as `<icon> <label>: <value>`, the caption in bold. There is no table, because Element X cannot show tables. A value that is not available is shown as `n/a`.
 
- **Title and release dates**: the title is linked to the PCGamingWiki page and has a block of its own. The next block has the release dates for Windows and Linux. If PCGamingWiki lists no native Linux release, Linux shows "via Proton" when ProtonDB rates the game Platinum, Gold, Silver or Bronze, and `n/a` otherwise.
- **Prices**: Steam price (Steam's store API, IsThereAnyDeal as fallback), GOG price, the best current deal with store and discount, and the all-time low. Prices are for the German store region (EUR). Without IsThereAnyDeal only the Steam price is filled.
- **Ratings**: the ProtonDB tier (emoji from `proton_emoji`, then the name) and the share of positive Steam reviews as percentage and bar. The bar is rounded down, so it is only full at 100 %. If a game has several Steam app IDs, the one with the most ProtonDB reports is used.
- **HowLongToBeat**: hours for story, extras and 100 % with a bar each. The bars are scaled to the longest of the three. A HowLongToBeat hit is only used if its name is similar enough to the title (similarity of at least 0.75, DLC excluded), so an unrelated game is not shown instead.
- **Pet the dog**: the curator's blurb, "not listed", or "listed, without a comment".
### Rendering
 
The card only uses `<p>`, `<br>`, bold, links and colored text. Colors are set with `data-mx-color`, which Element and Sable keep; a client that ignores it shows plain text. They are mid-tones that stay readable on light and dark themes: title, best deal, all-time low, ProtonDB tier and the bars. The bars are the characters `▰` (filled) and `▱` (empty), so they also work without colors. The text without markup has the same shape as the card: the lines under each other and a blank line between the blocks. Element X has not been tested.
 
### Can You Pet the Dog?
 
The curator's list (about 1000 entries) is looked up by Steam app ID. Steam offers no search by title, so the plugin reads the whole list (about 20 requests of 50 entries) and keeps it in the plugin data (key `petdog_curator_cache`) for 24 hours. The first `gd` after the cache expired waits for this crawl, which takes a few seconds. If a crawl fails, Steam is left alone for 15 minutes and the old list is used meanwhile. A game without Steam app ID shows "not listed". The crawl is logged at INFO level: why it starts, one line per page with the progress (for example `page 2 read, 100 of 1015 entries (9%)`), and a summary with the number of games and the duration. A failed crawl is logged as a warning with the reason, followed by an INFO line saying whether the old list is kept. Every lookup logs at least one INFO line as well: that the cached list is used (with its age), that the game has no Steam app ID, and whether the game is listed. The curator cache survives a restart of the bot, so after a restart within 24 hours no crawl starts and only these lookup lines appear.
 
### HowLongToBeat
 
HowLongToBeat has no official API. `howlongtobeatpy` follows the unofficial one and can break when the site changes. A failure is logged and the cells show `n/a`; the rest of the card is not affected. Without `howlongtobeatpy` installed the cells show `n/a` as well.
 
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
 
## External Requirements
 
- [requests](https://pypi.org/project/requests/) to query the APIs of PCGamingWiki, ProtonDB, Steam and IsThereAnyDeal, and Steam's curator list
- [howlongtobeatpy](https://pypi.org/project/howlongtobeatpy/) (optional) for the HowLongToBeat playtimes
 