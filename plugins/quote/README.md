Plugin: quote
===
Store conversations as quotes to be displayed later.  
**Attention**: Quotes are currently bot-global, e.g. accessible from *any* room the bot is in. This allows for 
circumventing power level restrictions of privileged commands. It is recommended to configure `manage_quote_rooms` to 
prevent this.

## Commands
### quote
Post quotes, either randomly, by id, or by search string  
Usage: `quote [id|search string [match]]`  

Example: post a random quote:  
`quote`
> **Quote 17**:  
> &lt;Sheldon&gt; Do you know what's interesting about caves, Leonard?  
> &lt;Leonard&gt; What?  
> &lt;Sheldon&gt; Nothing!

The bot reacts to the quote with the reactions it has received when posted before. Reactions to the last 100 quotes the
bot has posted are stored with the quote.

Example: post quote 1:  
`quote 1`
> **Quote 1**:  
> &lt;Sheldon&gt; Do you know what's interesting about caves, Leonard?  
> &lt;Leonard&gt; What?  
> &lt;Sheldon&gt; Nothing!

With nickname linking enabled (`quote_links`), nicknames matching users of the room are linked to them.

Example: post one of the quotes containing the word "caves", displaying the number of matching quotes:  
`quote caves`
> **Quote 1**:  
> &lt;Sheldon&gt; Do you know what's interesting about caves, Leonard?  
> &lt;Leonard&gt; What?  
> &lt;Sheldon&gt; Nothing!  
>   
> Match 1 of 2

If nothing matches, the bot answers `No quote found matching ['test']`, an unknown id `Quote 999 not found`, and without
any quotes `Error: no quotes stored`.

Example: post the second quote containing the word "caves":  
`quote caves 2`
> **Quote 42**:  
> &lt;Leonard&gt; We could go caving.  
> \* Sheldon shakes his head  
>   
> Match 2 of 2

Actions (`* nick text`) are shown as `\* Sheldon shakes his head`, annotations as `[text]`.


### quote_add
Add a quote, using either matrix- or irc-style formatting.  
Usage: `quote_add <text of the quote>`

Example: add a quote using irc-style (all in one line, use ` | ` for line breaks):
`quote_add <Sheldon> Do you know what's interesting about caves, Leonard? | 
<Leonard> What? | <Sheldon> Nothing!`

Example: add a quote using matrix-style (separate lines, but all in one message, allows for c&p'ing from matrix 
clients):  
`quote_add Sheldon`  
`Do you know what's interesting about caves, Leonard?`  
`Leonard`  
`What?`  
`Sheldon`  
`Nothing!`  

Example: add a quote using matrix-style with annotations:  
`quote_add [Leonard and Sheldong walking down the stairs of their building]`  
`Sheldon`    
`Do you know what's interesting about caves, Leonard?`    
`Leonard`  
`What?`  
`Sheldon`  
`Nothing!`  

Each way of adding a quote is answered with its id:
> Quote 17 added

Without text, the bot answers `Usage: quote_add <quote_text>`.

### quote_del (Power Level: 50)
Delete (hide) a quote by id. The quote can be restored by `quote_restore`.  
Usage: `quote_del 1`
> Quote 1 deleted

An unknown id is answered with `Quote 1 not found`.

### quote_restore (Power Level: 50)
Restore (unhide) a quote by id deleted by `quote_del`.  
Usage: `quote_restore 1`
> Quote 1 restored

### quote_links (Power Level: 100)
Toggle automatic nickname linking. Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `quote_links`
> Nick linking: True

### quote_links_fuzzy (Power Level: 100)
Toggle fuzzy matching for nickname linking. If enabled, nicknames are also linked to similar display names, otherwise
only exact (case-insensitive) matches are linked. Only takes effect while nickname linking is enabled (see
`quote_links`).  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `quote_links_fuzzy`
> Fuzzy matching for nick linking: True

### quote_replace (Power Level: 50)
Replace a specific quote with the supplied text - destructive, can not be reverted.  
See `quote_add` for accepted quote formats.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
Usage: `quote_replace <quote-id> <text of the quote>`

Example:
`quote_replace 1 [Leonard and Sheldong walking down the stairs of their building]`  
`Sheldon`    
`Do you know what's interesting about caves, Leonard?`    
`Leonard`  
`What?`  
`Sheldon`  
`Nothing!`  

> **Quote 1**:  
> [Leonard and Sheldong walking down the stairs of their building]  
> &lt;Sheldon&gt; Do you know what's interesting about caves, Leonard?  
> &lt;Leonard&gt; What?  
> &lt;Sheldon&gt; Nothing!

The message can be expanded to show the old version of the quote (`**Old:**`).

### quote_replace_nick (Power Level: 50)
Replace a nickname in *ALL QUOTES* with another nickname - destructive, can not be reverted. USE WITH CAUTION!  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
This creates a backup of the plugin's data before replacing the nicknames.  
By default, the bot will add an `<new_nick> as <old_nick>`-annotation to the quote to make sure the old nick is not 
lost (in case it is relevant to the content of the quote). This can be skipped with the `-s`-Switch.  
The added annotation can also be removed from the affected quotes by editing them afterwards.

Usage: `quote_replace_nick [-s] <old_nick> <new_nick>`  
(`-s` switch skips adding an annotation)

Example:

`quote_replace_nick VooDoo-NA VooDoo`
> **67** occurrences of **'VooDoo-NA'** replaced by **VooDoo** in **46** quotes.

The message can be expanded to list the affected quotes (`Affected quotes: 3, 7, 12, …`).

### quote_del_annotations (Power Level: 50)

Remove all annotations from a specific quote - destructive, can not be reverted.  
Only usable on configured rooms, if `manage_quote_rooms` is set.  
This creates a backup of the plugin's data before removing the annotations.  
Usage: `quote_del_annotations <id>`

Example: `quote_del_annotations 1`  
The bot answers with the quote without its annotations, which can be expanded to show the old version (`**Old:**`),
like `quote_replace`.

### quote_upgrade (Power Level: 100)

Upgrade all Quotes to the most recent version, only needed if there is a change in storing quotes. There will be a
warning on startup, should this be required in the future. Only usable on configured rooms, if `manage_quote_rooms` is
set.  
Usage: `quote_upgrade`
> Success: upgraded 0 of 120 Quotes to Version 2

### quote_stats

Display various stats about the currently stored quotes  
Usage: `quote_stats [full]`

Example: Display short quote stats:  
`quote_stats`  
> **Total Quotes:** 120  
> **Highest ID:** 123  
> **Shortest Quote:** 15 (22 chars)  
> **Longest Quote:** 87 (1043 chars)  
> **Highest Legacy Rank:** 12 (5)  
> **Most Reactions:** 42 (3)  
>   
> **Most Participated** (Top 5 of 31 in `quote_stats full`):  
> Sheldon: 25  
> Leonard: 18  
> Penny: 12  
> Howard: 9 (['3', '8', '15', '22', '40', '51', '63', '77', '90'])  
> Raj: 7 (['5', '9', '16', '33', '48', '70', '101'])

Participants of fewer than 10 quotes are listed with the quotes' ids.

Example: Display full quote stats:  
`quote_stats full`  
The same stats, headed `**Most Participated** (Expand message for full stats):`, the message can be expanded to list all
participants.

## Configuration
This plugin allows configuration in `quote.yaml`:
- `manage_quote_rooms`: Optional list of room-ids the plugin will allow quote-modifications on (Default: none)

## External Requirements
- none
