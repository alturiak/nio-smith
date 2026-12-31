Plugin: quote
===
Store conversations as quotes to be displayed later.  
Quotes are kept per room: each room only shows, searches and changes its own quotes, and those other rooms share with it
(`quote_share`). Their ids are unique across rooms. When a room is upgraded, its quotes and shares move to the new room.

## Commands
### quote
Post quotes, either randomly, by id, or by search string  
Usage: `!quote [id|next|prev|search string [match]]`  

Example: post a random quote:  
`!quote`
> **Quote 17**:  
> &lt;Moss&gt; I came here to drink milk and kick ass.  
> &lt;Moss&gt; And I've just finished my milk.

The bot reacts to the quote with the reactions it has received when posted before. Reactions to the quotes the bot has
posted are stored with the quote, however old the message, each user's reaction with an emoji counts once: the message
carries the quote's id (see [Messages showing items](../../docs/PLUGINS.md#messages-showing-items)). How many are stored is
limited, see [Limits](#limits).

Example: post quote 1:  
`!quote 1`
> **Quote 1**:  
> &lt;Moss&gt; I came here to drink milk and kick ass.  
> &lt;Moss&gt; And I've just finished my milk.

Quotes are posted as messages, without mentioning anyone. With nickname linking enabled (`quote_links`), nicknames
matching users of the room are linked to them, which doesn't notify them either. If a nickname matched the display name of
a member of the room when the quote was added, it's linked to them even after they've changed their display name.

Example: post one of the quotes containing the word "milk", displaying the number of matching quotes:  
`!quote milk`
> **Quote 1**:  
> &lt;Moss&gt; I came here to drink milk and kick ass.  
> &lt;Moss&gt; And I've just finished my milk.  
>   
> Match 1 of 2

If nothing matches, the bot answers `No quote found matching ['test']`, an unknown id or one of another room with the
nearest ids shown in the room, e.g. `Quote 8 not found, the nearest are 7 and 12`, and in a room without quotes
`Error: no quotes stored`. `quote_list` lists the ids of the quotes shown in the room, `quote_search` all quotes matching
search terms.

Example: post the second quote containing the word "milk":  
`!quote milk 2`
> **Quote 42**:  
> &lt;Roy&gt; Did you drink my milk?  
> \* Moss looks at the empty carton  
>   
> Match 2 of 2

Actions (`* nick text`) are shown as `\* Moss looks at the empty carton`, annotations as `[text]`. Markdown and HTML in
quotes are shown as text.

Words in quotation marks are searched for as one term, e.g. `!quote "drink my milk"`. Apostrophes, as in `!quote don't`,
don't need to be balanced.

Example: post the quote after the one posted last in the room, or before it:  
`!quote next`, `!quote prev`

Without a quote posted before, they post the first or the last quote. At the end, the bot answers e.g.
`No quote after 123`. To search for the word "next", put it in quotation marks: `!quote "next"`.

### quote_list
List the ids of the quotes shown in the room, or the quotes from an id on with their first line  
Usage: `!quote_list [<id>]`

Example: `!quote_list`
> **Quotes of this room:** 1–5, 9, 12, 13  
> **Shared by Basement (`!mkCvbnQAQkRKbBzWan:pack.rocks`):** 17–20  
>
> `!quote_list <id>` lists the quotes from an id on with their first line.

Three or more ids in a row are shown as a range. Deleted quotes aren't listed.

Example: `!quote_list 12`
> **Quotes from 12 on:**  
> 12: &lt;Moss&gt; I came here to drink milk and kick ass.  
> 13: \* Roy hides under his desk  
> 17: &lt;Douglas&gt; Sauce

Up to 5 quotes are listed, with their first message or action shortened to 80 characters, followed by e.g.
``More: `!quote_list 54` `` if there are more. An id above the last one is answered with
`No quotes from 200 on, the last one is 123`.

### quote_search
List the quotes matching search terms, with the line they're found in  
Usage: `!quote_search <search terms>`

Example: `!quote_search milk`
> **2 quotes match** milk:  
> 1: &lt;Moss&gt; I came here to drink milk and kick ass.  
> 42: &lt;Roy&gt; Did you drink my milk?  
>
> `!quote <id>` posts one of them.

Search terms are matched like those of `quote`. Up to 5 quotes are listed, followed by e.g. `… and 12 more`.

`quote` and `quote_search` look for at most 500 characters, each different word counted once, otherwise the bot answers e.g.
`That's too much to search for: 700 characters, at most 500 are possible.`


### quote_add
Add a quote, using either matrix- or irc-style formatting.  
Usage: `!quote_add <text of the quote>`

Example: add a quote using irc-style (all in one line, use ` | ` for line breaks):
`!quote_add <Moss> I came here to drink milk and kick ass. | <Moss> And I've just finished my milk.`

Example: add a quote using matrix-style (separate lines, but all in one message, allows for c&p'ing from matrix 
clients):  
`!quote_add Moss`  
`I came here to drink milk and kick ass.`  
`Moss`  
`And I've just finished my milk.`  

Example: add a quote using matrix-style with annotations:  
`!quote_add [Moss and Roy in the basement of Reynholm Industries]`  
`Moss`    
`I came here to drink milk and kick ass.`    
`Moss`  
`And I've just finished my milk.`  

Each way of adding a quote is answered with its id:
> Quote 17 added

In matrix-style, each nickname needs a message in the following line, otherwise the bot answers e.g.
`Error: the nickname in line 3 has no message, quote not added`.

Without text, the bot answers ``Usage: `!quote_add <quote_text>` ``.

A quote can have at most 100 lines and 5000 characters, nicknames included, otherwise the bot answers e.g. `That's too long
for a quote: 7000 characters, at most 5000 are possible.` Longer quotes stored by earlier versions are kept, but shown
shortened, followed by e.g. `… and 20 more lines`. See also [Limits](#limits).

### quote_del (Power Level: 50)
Delete (hide) a quote by id. The quote can be restored by `quote_restore`.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_del 1`
> Quote 1 deleted

An unknown id is answered with the nearest ids of the room's own quotes, e.g. `Quote 8 not found, the nearest are 7 and
12`, a quote which has been deleted already with
`Quote 1 is already deleted`.

### quote_restore (Power Level: 50)
Restore (unhide) a quote by id deleted by `quote_del`.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_restore 1`
> Quote 1 restored

A quote which isn't deleted is answered with `Quote 1 isn't deleted`.

### quote_share (Power Level: 50)
Share the quotes of the room with another room, which shows and searches them like its own, with the reactions they get
there. They can only be changed in the room they belong to, other rooms answer
`Quote 1 is shared by another room and can only be changed there`. Quotes another room shares with this one aren't shared
on. Both the bot and the user sharing the quotes need to be members of the other room, which is told about it.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_share [<room>]`, the other room by its id, address (`#name:server`) or a link to it

Power level 50 is needed in the other room too.

Example: `!quote_share !mkCvbnQAQkRKbBzWan:pack.rocks`
> Quotes of this room are now shared with Basement (`!mkCvbnQAQkRKbBzWan:pack.rocks`): they're shown there, but can only
> be changed here.

In the other room:
> This room now shows the quotes of IT Crowd (`!rdBDrHapAsYdvmgGMP:pack.rocks`), shared by @jen:pack.rocks.

Without a room id, the bot lists the rooms the quotes are shared with, and the rooms sharing their quotes with this one:
> Quotes of this room are shared with:  
> - Basement (`!mkCvbnQAQkRKbBzWan:pack.rocks`)
>
> Usage: `quote_share <room id>`, `quote_unshare <room id>`

A room the bot or the user isn't in is answered with e.g.
``Error: I'm not in the room `!mkCvbnQAQkRKbBzWan:pack.rocks`, quotes not shared``.

### quote_unshare (Power Level: 50)
Stop sharing the quotes of the room with another room.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_unshare <room>`
> Quotes of this room are no longer shared with Basement (`!mkCvbnQAQkRKbBzWan:pack.rocks`)

### quote_links (Power Level: 100)
Toggle automatic nickname linking in the room. Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_links`
> Nick linking: True

### quote_links_fuzzy (Power Level: 100)
Toggle fuzzy matching for nickname linking in the room. If enabled, nicknames are also linked to similar display names, otherwise
only exact (case-insensitive) matches are linked. Only takes effect while nickname linking is enabled (see
`quote_links`).  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_links_fuzzy`
> Fuzzy matching for nick linking: True

### quote_replace (Power Level: 50)
Replace a specific quote with the supplied text, which can be undone with `quote_undo`.  
See `quote_add` for accepted quote formats.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_replace <quote-id> <text of the quote>`

Example:
`!quote_replace 1 [Moss and Roy in the basement of Reynholm Industries]`  
`Moss`    
`I came here to drink milk and kick ass.`    
`Moss`  
`And I've just finished my milk.`  

> **Quote 1**:  
> [Moss and Roy in the basement of Reynholm Industries]  
> &lt;Moss&gt; I came here to drink milk and kick ass.  
> &lt;Moss&gt; And I've just finished my milk.

The message can be expanded to show the old version of the quote (`**Old:**`).

### quote_undo (Power Level: 50)
Undo the last change of a quote by `quote_replace`, `quote_replace_nick` or `quote_del_annotations`. Each earlier change
can be undone by using it again.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_undo <quote-id>`

Example: `!quote_undo 1`
> **Quote 1**:  
> &lt;Moss&gt; I came here to drink milk and kick ass.  
> &lt;Moss&gt; And I've just finished my milk.

The message can be expanded to show the version undone (`**Undone:**`). A quote which hasn't been changed is answered
with `Quote 1 hasn't been changed`.

### quote_replace_nick (Power Level: 50)
Replace a nickname in *ALL QUOTES* of the room with another nickname. USE WITH CAUTION!  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
This creates a backup of the plugin's data as `plugins/quote/quote.json.bak.{YYYYmmdd-HHMMSS-ffffff}` before replacing
the nicknames, if there are any to replace, and the change of each quote can be undone with `quote_undo`. The newest five
backups are kept, and the first one of each of the last five days with any.  
By default, the bot will add an `<new_nick> as <old_nick>`-annotation to the quote to make sure the old nick is not 
lost (in case it is relevant to the content of the quote). This can be skipped with the `-s`-Switch.  
The added annotation can also be removed from the affected quotes by editing them afterwards.

Usage: `!quote_replace_nick [-s] <old_nick> <new_nick>`  
(`-s` switch skips adding an annotation)

Example:

`!quote_replace_nick Moss-away Moss`
> **67** occurrences of **'Moss-away'** replaced by **Moss** in **46** quotes.

The message can be expanded to list the affected quotes (`Affected quotes: 3, 7, 12, …`).

### quote_del_annotations (Power Level: 50)

Remove all annotations from a specific quote, which can be undone with `quote_undo`.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `!quote_del_annotations <id>`

Example: `!quote_del_annotations 1`  
The bot answers with the quote without its annotations, which can be expanded to show the old version (`**Old:**`),
like `quote_replace`. A quote without annotations is answered with `Quote 1 has no annotations`.

### quote_stats

Display various stats about the quotes of the room  
Usage: `!quote_stats [full]`

Example: Display short quote stats:  
`!quote_stats`  
> **Total Quotes:** 120  
> **Highest ID:** 123  
> **Shortest Quote:** 15 (22 chars)  
> **Longest Quote:** 87 (1043 chars)  
> **Highest Legacy Rank:** 12 (5)  
> **Most Reactions:** 42 (3)  
>   
> **Most Participated** (Top 5 of 31 in `quote_stats full`):  
> Moss: 25  
> Roy: 18  
> Jen: 12  
> Douglas: 9 (3, 8, 15, 22, 40, 51, 63, 77, 90)  
> Richmond: 7 (5, 9, 16, 33, 48, 70, 101)

Participants of fewer than 10 quotes are listed with the quotes' ids. Deleted quotes aren't counted. `Highest Legacy Rank`
(how often quotes were shown on irc) and `Most Reactions` are only shown if a quote has a rank or reactions.

Example: Display full quote stats:  
`!quote_stats full`  
The same stats, headed `**Most Participated** (Expand message for full stats):`, the message can be expanded to list all
participants, as far as they fit into a message (`… and 200 more`). Long nicknames are shortened to 80 characters.

## Limits
All quotes are kept in memory, so their number is limited:
- A user can have added at most 1000 quotes, in all rooms together. The next one is answered with `You have added 1000
  quotes in all rooms, at most 1000 are possible.` until some are deleted.
- All quotes together can have 10 million characters. Nicknames, earlier versions and deleted quotes count as well, each
  quote 200 and each line 50 characters more. Above that, quotes can't be added or made longer (`There's no room for more
  quotes in the bot's memory.`), and the log names the rooms with the most, at most once a day.
- The last 10 changes of a quote can be undone.
- Reactions to quotes aren't stored, without an answer, if they have more than 100 characters, or beyond:
  - 10 different ones of a user to a quote, and 2000 of a user in all rooms together
  - 50 different emoji and 50 different texts or pictures per quote. Those stored already can still be used by anyone
  - 10 seconds of the bot's time per minute, which are usually enough for hundreds of reactions
  - 3 million characters of all reactions together, each one counting 50 more. The log names the rooms with the most then

Quotes stored above these limits are kept, posted, and can be deleted. Reactions stored by earlier versions which are too
long or too many for a quote are removed when the bot starts, the least used ones first, after saving a copy of the data as
`plugins/quote/quote.json.bak.{YYYYmmdd-HHMMSS}`. To make room, the bot's admin can stop the bot and
remove quotes from `quote.json` in the plugin's data.

## Configuration
This plugin allows configuration in `quote.yaml`:
- `manage_quote_rooms`: Optional list of room-ids the plugin will allow quote-modifications on (Default: none). The
  commands change the quotes of the room they're used in.
- `legacy_room`: Optional room-id the quotes stored without a room by earlier versions are moved to (Default: none).
  Until it's set, these quotes aren't shown in any room.

## Storage
The quotes are stored in `plugins/quote/quote.json` as plain JSON, per room, with who added, deleted or changed them and
when, earlier versions of changed quotes, the users who reacted to them, and the rooms they're shared with. Quotes stored
by earlier versions of the plugin (jsonpickle objects) are converted when the plugin starts, after saving a backup as
`plugins/quote/quote.json.bak.v1.{YYYYmmdd-HHMMSS}`. Quotes of rooms upgraded meanwhile are moved to their replacement
then.

## External Requirements
- none
