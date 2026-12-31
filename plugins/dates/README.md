Plugin: dates
===
Add dates-plugin to store dates, recurring dates and birthdays. Post reminders/birthday wishes at the start of the day
and at the actual time of the event. All entries and posted reminders are **room-specific**.

Numeric dates are read day first: `10.01.2027` is January 10, also `10/01/2027`, `10.01.27` and, without a year,
`10.1.` (see `date_order` in [Configuration](#configuration)). Dates starting with a four-digit year (`2027-01-10`) are
always read as year, month and day. Two-digit years are at most 20 years ahead: `27` is 2027, `68` is 1968.

Dates are read in German and English (`languages`), with what German speakers usually write: `morgen 19 Uhr`,
`Freitag um 19:30`, `nächsten Montag`, `am 10.1. um 19:30`, `9h`. Almost any other common format may be used:
  - Generic parsing of dates in over 200 language locales plus numerous formats in a language agnostic fashion, for the
    languages set with `languages`.
  - Generic parsing of relative dates like: '1 min ago', '2 weeks ago', '3 months, 1 week and 1 day ago', 'in 2 days', 
    'tomorrow'.
  - Generic parsing of dates with time zones abbreviations or UTC offsets like: 'August 14, 2015 EST', 'July 4, 2013 
    PST', '21 July 2013 10:15 pm +0500'.

See [dateparser](https://pypi.org/project/dateparser/) for details.

Dates entered without a time of day (`25.05.2030`, `next friday`, `tomorrow`, `in 3 days`) are stored without one, and get
a reminder at the start of their day only. Dates entered without a year (`12.6.`, `June 12`) are the next one to come.
Dates in the past can be added, e.g. to keep them for reference, but aren't reminded of: the confirmation says so
(`Date party added for today 20:00 (2 h ago). It's in the past, there won't be a reminder.`).

Dates can recur yearly, monthly or weekly, from their date on. Monthly dates on a day a month doesn't have (e.g. the
31st) occur on its last day, yearly dates and birthdays on February 29 on February 28 in other years (see
[Configuration](#configuration)).

Dates are shown one per line, with an emoji (📅 dates, 🔁 recurring dates, 🎂 birthdays), their name, when they are and
how long until them, how they recur, the age of the birthday person or the anniversary of a yearly date if its year is
known, and their description, separated by ` · `. Dates without a time of day are shown without one, recurring dates
and birthdays at their next occurrence, yearly ones without the year, birthdays with the birthday person's current
display name. Dates are shown with their weekday, as `Sa., 25.05.2030` or `Sa., 25.05.2030, 11:00`, yearly ones as
`Mi., 22.09.`, so that a date that has been read differently than meant stands out. Dates and birthdays of today or
within the next 24 hours are bold, past dates grey.

## Limits

The bot keeps all dates in memory, past ones too. So that nobody can use it up:
- a user can have added 1000 dates and birthdays, in all rooms together. The next one is answered with ❌ until they or a
  moderator delete some.
- all dates together can have 10 million characters, each date counting 200 in addition to its name and description. That's
  about 40000 ordinary dates. Once that's reached, no more are added, and the log has a warning once a day naming the rooms
  with the most. Either delete dates there with `!date_del`, or stop the bot, remove the rooms' ids with what belongs to
  them from `dates.json` in the plugin's data folder, and start it again.

What's stored above these limits is kept, reminded of, and can be changed and deleted.

## Commands

- `!date <name> <date> [description]` adds a date without quotes: the words after the name that read as a date are the
  date, the rest is the description (`!date standup monday 09:00 Have you tried turning it off and on again?`). A
  number of one or two digits right after the date belongs to the description (`!date party Freitag 2 Kisten Bier`),
  unless it follows the name of a month (`September 22`). Quotes are needed for names with spaces, and for dates followed
  by words the date would take: `!date "launch day" "in 3 days" 42 rockets`.
- Names of dates have at most 100 characters, descriptions 1000. Longer ones are answered with ❌ and not stored, those
  stored by earlier versions are shown shortened, and are found by their number in `!dates`.
- A user can have added 1000 dates and birthdays, in all rooms together. See [Limits](#limits).
- Commands about a date (`!date <name>`, `!date_edit`, `!date_del`) find it:
  - by replying to a message showing it, e.g. the confirmation of `!date` or the answer to `!date <name>`, without the
    name: replying `!date_edit 11.01.2027 19:30` corrects a date that has been read differently than meant. Messages
    from earlier versions are read by their wording. Replying to a message that shows no date is answered with
    ``I can't tell which date that message shows. Add its name: `!date_edit <name> 11.01.2027 19:30` `` and ❌.
  - by its number in `!dates`, replying to the list (`!date_del 2`) or in the room's latest list without replying
  - by its name, in any case, or the beginning of it if only one date begins like that (`!date tow`)
  - birthdays by the display name or user id of the birthday person

### date
Usage: `!date [<name> [<date> [description]]] [--yearly|--monthly|--weekly]`  
Without arguments, display the next upcoming date or recurring date, and the next birthday, which may be today. With a
name or number, display that date or birthday. With a date after the name, add a date or birthday.

Example: `!date`
> 📅 **second_breakfast · tomorrow**  
> 🎂 **marty** · Sa., 12.06. · in 6 months · turns 59

The birthday person is named, not linked, so that asking doesn't notify them. A recurring date whose time has passed
today is shown with its next occurrence. Without upcoming dates, the bot answers `No upcoming dates for this room.`,
followed by the next birthday if there is one, without any dates at all ``No dates stored. Try `!date <name> <date>`.``

Example: `!date towel_day`, or `!date tow`
> 📅 **towel_day** · Sa., 25.05.2030 · in 3 years · Don't forget your towel

Example: a birthday  
`!date marty`
> 🎂 **marty** · Sa., 12.06. · in 6 months · turns 59

An unknown name is answered with ``No date `unknown` in this room, `!dates` lists them.`` and ❌, a beginning several
names share with the first five of them.

Example: `!date second_breakfast tomorrow`  
Add a date called "second_breakfast" for the next day, without a time of day.
> Date second_breakfast added for tomorrow.

The bot also reacts to the command with ✅.

Example: `!date flux_capacitor in 88 days Great Scott!`  
Add a date called "flux_capacitor" 88 days in the future, without a time of day, with the description "Great Scott!".

Example: `!date elevenses morgen 11 Uhr`  
Add a date called "elevenses" for tomorrow at 11:00.
> Date elevenses added for tomorrow 11:00 (in 21 h).

Example: `!date towel_day 25.05.2030 Don't forget your towel`  
Add a date called "towel_day" for May 25, 2030, without a time of day.
> Date towel_day added for Sa., 25.05.2030 (in 3 years).

Example: `!date start_of_unixtime 01.01.1970 00:00:00 The dawn of time`  
Add a date called "start_of_unixtime" for January 1, 1970 at 00:00:00 with the description "The dawn of time".
> Date start_of_unixtime added for Do., 01.01.1970, 00:00 (57 years ago). It's in the past, there won't be a reminder.

Example: `!date hobbit_day 22.9. Happy birthday, Bilbo and Frodo! --yearly`  
Add a date recurring every year, with `--monthly` every month, with `--weekly` every week. The option can be anywhere
after the name, also with a dash (`—yearly`), as phones often replace `--`.
> Yearly date hobbit_day added for Mi., 22.09. (in 9 months).

Example: `!date back_to_the_future_day 1985-10-26 01:21 Doc meets Marty at Twin Pines Mall --yearly`  
A yearly date with a year shows its anniversary, with a time of day it's reminded of at that time each year.
> Yearly date back_to_the_future_day added for Di., 26.10., 01:21 (in 10 months, 42nd anniversary).

Example: `!date standup monday 09:00 Have you tried turning it off and on again? --weekly`
> Weekly date standup added for Mo., 14.12.2026, 09:00 (in 5 days).

Example: `!date marty 12.06.1968`  
If the name is the display name of a user of the room, a birthday is stored instead. Its year is kept if it's given,
which a birthday doesn't need (`!date marty 12.6.`). Birthdays recur yearly, `--monthly` and `--weekly` are refused
for them, and have no description.
> Birthday of marty added for Sa., 12.06. (in 6 months, turns 59).

If one was stored before, it's replaced:
> Birthday of marty changed from 11.06.1968 to Sa., 12.06. (in 6 months, turns 59).

Example: a name that is stored already  
`!date towel_day 25.05.2031`
> Error: date towel_day already exists:  
> 📅 **towel_day** · Sa., 25.05.2030 · in 3 years · Don't forget your towel

A date has at most 100 characters, its description may be longer. One that can't be read is answered with examples of dates
in the configured order (`date_order`) and ❌:
> Couldn't read `Silvester` as a date. Dates look like `10.01.2027 19:30`, `10.1.`, `morgen 19 Uhr`, `in 3 days` or
> `next friday 8pm`.

Several options are answered with the usage and the examples above.

See [dateparser](https://pypi.org/project/dateparser/) for more information on accepted date formats.

### dates
Usage: `!dates`  
Display a list of all dates and birthdays of the current room, numbered for the other commands: dates by their time,
followed by recurring dates and birthdays by their next occurrence. Descriptions are shortened to 200 characters,
`!date <name>` shows them in full.

A message has room for about 200 dates. If there are more, the list shows the next dates and birthdays, then the latest
past dates, and ends with how many are missing: `not shown: 12 later, 340 past`. Those are kept, and still found by their
name.

Example: `!dates`
> **Dates of this room**  
> 1. 📅 **second_breakfast · tomorrow**  
> 2. 📅 **towel_day** · Sa., 25.05.2030 · in 3 years · Don't forget your towel  
> 3. 🔁 **standup** · Mo., 14.12.2026, 09:00 · in 5 days · weekly · Have you tried turning it off and on again?  
> 4. 🎂 **marty** · Sa., 12.06. · in 6 months · turns 59  
> 5. 🔁 **hobbit_day** · Mi., 22.09. · in 9 months · yearly · Happy birthday, Bilbo and Frodo!  
> *2 dates · 2 recurring dates · 1 birthday*

The bot reacts with ❌ if there are no dates for the room.

### date_edit
Usage: `!date_edit [<name or number>] <date or -> [description] [--yearly|--monthly|--weekly|--once]`  
Change the date, description or recurrence of a date, or the date of a birthday, the name left out replying to a
message showing it. `-` keeps the date, a missing description the description, `""` removes it, a missing option the
recurrence. `--once` makes a recurring date a single one. Who may change an entry is the same as for `date_del`.

Example: `!date_edit towel_day 25.05.2031`
> Date towel_day changed to So., 25.05.2031 (in 4 years).

Example: replying to that answer: `!date_edit - So long, and thanks for all the fish --yearly`
> Yearly date towel_day changed to So., 25.05. (in 4 years).

Example: `!date_edit marty 11.06.1968`
> Birthday of marty changed to Fr., 11.06. (in 6 months, turns 59).

A date that can't be found is answered as by `!date <name>`, a description or option for a birthday with
``Birthdays recur yearly and have no description. Usage: `!date_edit <username> <date>` ``.

### date_del
Usage: `!date_del [<name or number>]`  
Delete a date or birthday, the name left out replying to a message showing it

Example: `!date_del towel_day`, or replying `!date_del 2` to the list  
The bot reacts to the command with ✅. A date that can't be found is answered as by `!date <name>`.

Everyone can delete the dates they have added and their own birthday, entries added by others need power level 50
(`power_level`), also to replace a birthday by adding it again. Otherwise, the bot answers e.g. `Changing towel_day, added by arthur, requires power level 50.` and ❌.

### date_add, date_list, date_next, date_show
Deprecated, they'll be removed in a later release: `!date_add` works like `!date <name> <date>`, `!date_list` like
`!dates`, `!date_next` like `!date` and `!date_show` like `!date <name>`.

## Automatic messages

### Reminders
On the day of a date or recurring date, at 08:00 (`reminder_time`), the bot posts a reminder to the room it has been
added in:
> ⏰ **towel_day** is today · Don't forget your towel

with the time, if the date has one (`⏰ **elevenses** is today · 11:00`), and when the time of the date is reached:
> 🔔 **elevenses** is now

Yearly dates with a year show their anniversary (`⏰ **back_to_the_future_day** is today · 01:21 · 42nd anniversary`).
Dates without a time of day only get the reminder at the start of the day, dates with a time before `reminder_time` only
the one at their time. Each reminder is posted once: adding a birthday again on its day doesn't post it again.

### Birthdays
On a birthday, at 08:00 (`reminder_time`), the bot mentions the room and reacts with 3 to 6 random celebratory emoji
(🎉, 🎈, 🍺, …), naming the age if the year of birth is known:
> 🎉 @room, it's [marty](https://matrix.to/#/@marty:example.org)'s 59th birthday! 🎉

The whole room is only notified (`@room`) if the birthday was added by the birthday person or a user with the configured
`power_level`. Others are announced without it.

During the birthday, when the birthday person posts a message, someone mentions them or writes their current display
name, the bot answers with a random
[chat effect](https://github.com/element-hq/element-web/blob/develop/apps/web/src/effects/index.ts) of Element (Web and
Desktop), at most once an hour per room (`celebration_interval`): confetti 🎉, fireworks 🎆, rainfall 🌧️, snowfall ❄️,
space invaders 👾 or hearts 💝. The display name counts as a word of its own, in any case and next to any punctuation:
for a birthday person named `al`, `Al!`, `al:`, `al.` or `al,` celebrate, `verbal` doesn't. The message has the
effect's message type, e.g. `nic.custom.confetti`, so that Element shows the effect to everyone
who has the room open. Other clients, including Element X, show the emoji.

## Configuration
`dates.yaml`, all items are optional:
- `reminder_time`: time of day of the reminders at the start of the day and of the birthday announcements, in the bot's
  time zone, quoted, as YAML reads times like 18:30 as numbers otherwise (default: `"08:00"`)
- `leap_day`: when yearly dates and birthdays on February 29 occur in years without one: `february_28`, `march_1` or
  `leap_years_only` (default: `february_28`)
- `power_level`: power level required to change or delete entries added by others, and for birthdays added for others to
  be announced to the whole room (default: 50)
- `celebration_interval`: minimum number of minutes between the chat effects celebrating birthday persons in a room
  (default: 60)
- `date_order`: the order of day, month and year in numeric dates: `DMY` (`10.01.2027` is January 10), `MDY`
  (`01/10/2027` is January 10) or `YMD` (default: `DMY`)
- `languages`: the languages dates are entered in, as language codes
  [dateparser knows](https://dateparser.readthedocs.io/en/latest/supported_locales.html), e.g. `[de, en, fr]`. German
  phrases like `19 Uhr` and `nächsten Montag` are read with any (default: `[de, en]`)

## Storage
The entries are stored per room in `plugins/dates/dates.json`, as plain JSON (`dates`), the reminders posted for today's
entries separately (`reminded`), and the room's latest list of `!dates`, whose numbers commands refer to without
replying (`lists`). The bot's messages showing entries carry which ones they show themselves, in their content, for
commands replying to them (see [Messages showing items](../../docs/PLUGINS.md#messages-showing-items)).
```json
{
  "dates": {
    "version": 2,
    "rooms": {
      "!room:example.org": {
        "dates": {
          "towel_day": {"date": "2030-05-25", "description": "Don't forget your towel", "added_by": "@arthur:example.org", "added": "2026-12-08T22:00:00+01:00"},
          "elevenses": {"date": "2030-05-25T11:00:00+02:00"},
          "hobbit_day": {"date": "--09-22", "repeat": "yearly"},
          "standup": {"date": "2026-12-14T09:00:00+01:00", "repeat": "weekly"}
        },
        "birthdays": {
          "@marty:example.org": {"date": "1968-06-12"}
        }
      }
    }
  },
  "reminded": {
    "!room:example.org": {"dates": {"elevenses": {"occurrence": "2030-05-25T11:00:00+02:00", "stage": "day"}}}
  },
  "lists": {"!room:example.org": "$list"}
}
```
Dates are stored as `YYYY-MM-DD` without a time of day, with one as ISO 8601 with their UTC offset, yearly dates and
birthdays without a year as `--MM-DD`. The date of a recurring date is its first occurrence. Data of earlier versions
(`stored_dates`) is converted when the plugin starts, after saving a backup as
`plugins/dates/dates.json.bak.v1.{YYYYmmdd-HHMMSS}`, and logged as
`dates: migrated {n} of {total} dates and birthdays to the storage format of version 2`. Earlier versions can't read the
new format.

## External Requirements
- [dateparser](https://pypi.org/project/dateparser/) to allow for almost arbitrary input format of dates
