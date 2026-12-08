Plugin: dates
===
Add dates-plugin to store dates, yearly dates and birthdays. Post reminders/birthday wishes at the start of the day and
at the actual time of the event. All entries and posted reminders are **room-specific**.

Almost any common format (and language) may be used to enter the date:
  - Generic parsing of dates in over 200 language locales plus numerous formats in a language agnostic fashion.
  - Generic parsing of relative dates like: '1 min ago', '2 weeks ago', '3 months, 1 week and 1 day ago', 'in 2 days', 
    'tomorrow'.
  - Generic parsing of dates with time zones abbreviations or UTC offsets like: 'August 14, 2015 EST', 'July 4, 2013 
    PST', '21 July 2013 10:15 pm +0500'.

See [dateparser](https://pypi.org/project/dateparser/) for details.

Dates entered without a time of day (`2030-05-25`, `next friday`) are stored without one, and get a reminder at the start
of their day only. Dates entered without a year (`June 12`) are the next one to come.

Dates are shown one per line, with an emoji (📅 dates, 🔁 yearly dates, 🎂 birthdays), their name, when they are and how
long until them, and their description, separated by ` · `. Dates without a time of day are shown without one, yearly
dates and birthdays at their next occurrence without the year, birthdays with the birthday person's current display name.
Dates and birthdays of today or within the next 24 hours are bold, past dates grey.

## Commands

### date
Usage: `!date [name or username]`  
Display the next upcoming date and birthday, or a specific date, like `date_next` and `date_show`

Example: `!date`
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel  
> 🎂 **marty** · June 12 · in 6 months

### date_add
Usage: `!date_add <name or username> <date in most common formats> [description]`  
Add a date or birthday - dates consisting of multiple words must be enclosed in quotes.  

Example: `!date_add second_breakfast tomorrow`  
Add a date called "second_breakfast" for the next day at the same time of day.
> Date second_breakfast added for tomorrow 14:03.

The bot also reacts to the command with ✅.

Example: `!date_add flux_capacitor "in 88 days" "Great Scott!"`  
Add a date called "flux_capacitor" 88 days in the future at the same time of day.

Example: `!date_add towel_day 2030-05-25 "Don't forget your towel"`  
Add a date called "towel_day" for 25.05.2030, without a time of day.
> Date towel_day added for 2030-05-25 (in 3 years).

Example: `!date_add start_of_unixtime "01.01.1970 00:00:00" The dawn of time`
Add a date called "start_of_unixtime" for 01.01.1970 at 00:00:00 with the description "The dawn of time"

Example: `!date_add marty "1968-06-12"`  
If the name is the display name of a user of the room, a birthday is stored instead, which the bot only confirms by
reacting ✅. Its year is kept if it's given, which a birthday doesn't need (`!date_add marty "June 12"`). If one was
stored before, it answers `Birthday for @marty:example.org already stored as 1968-06-11, overwriting.`

Example: a name that is stored already  
`!date_add towel_day 2031-05-25`
> Error: date towel_day already exists:  
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel

A date that can't be parsed is answered with ``Invalid date. Usage: `date_add <name or username> <date> [description]` ``
and ❌, missing arguments with the usage and the examples above.

See [dateparser](https://pypi.org/project/dateparser/) for more information on accepted date formats.

### date_add_yearly
Usage: `!date_add_yearly <name> <date in most common formats> [description]`  
Add a date that recurs every year - dates consisting of multiple words must be enclosed in quotes.

Example: `!date_add_yearly hobbit_day "September 22" "Happy birthday, Bilbo and Frodo!"`
> Yearly date hobbit_day added for September 22 (in 9 months).

Example: `!date_add_yearly back_to_the_future_day "1985-10-26 01:21" "Doc meets Marty at Twin Pines Mall"`  
A yearly date with a time of day gets its reminders at that time each year.

Yearly dates are reminded of like dates, every year. A yearly date on February 29 comes up in leap years. Names are shared
with dates: a name that is stored already, as a date or a yearly date, is answered with the error of `date_add`, a name
that is the display name of a user of the room adds a birthday, as `date_add` does.

### date_del
Usage: `!date_del <name or username>`  
Delete a date, yearly date or birthday, the birthday given by the display name or user id of the birthday person (PL: 50)

Example: `!date_del towel_day`  
The bot reacts to the command with ✅, or with ❌ if there's no such date.

### date_list
Usage: `!date_list`  
Display a list of all dates and birthdays of the current room: dates by their time, followed by yearly dates and
birthdays by their next occurrence

Example: `!date_list`
> **Dates of this room**  
> 📅 **second_breakfast · tomorrow 14:03 · in 23 h**  
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel  
> 🎂 **marty** · June 12 · in 6 months  
> 🔁 **hobbit_day** · September 22 · in 9 months · Happy birthday, Bilbo and Frodo!  
> *2 dates · 1 yearly date · 1 birthday*

The bot reacts with ❌ if there are no dates for the room.

### date_next
Usage: `!date_next`  
Display the next upcoming date or yearly date for the current room, and the next birthday, which may be today

Example: `!date_next`
> 📅 **second_breakfast · tomorrow 14:03 · in 23 h**  
> 🎂 **marty** · June 12 · in 6 months

The birthday person is named, not linked, so that asking doesn't notify them. Birthdays on February 29 come up in leap
years. Without upcoming dates, the bot answers `No upcoming dates for this room.`, followed by the next birthday if there
is one, without any dates at all ``No dates stored. Try `date_add`.``

### date_show
Usage: `!date_show <name or username>`  
Display a specific date, yearly date or birthday, the birthday given by the display name or user id of the birthday person

Example: `!date_show towel_day`
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel

Example: a birthday  
`!date_show marty`
> 🎂 **marty** · June 12 · in 6 months

An unknown name is answered with `Error: date unknown not found.`

## Automatic messages

### Reminders
At the start of the day of a date or yearly date, the bot posts a reminder to the room it has been added in:
> ⏰ **towel_day** is today · Don't forget your towel

with the time, if the date has one (`⏰ **elevenses** is today · 11:00`), and when the time of the date is reached:
> 🔔 **elevenses** is now

Dates without a time of day only get the reminder at the start of the day. Each reminder is posted once: adding a
birthday or yearly date again on its day doesn't post it again.

### Birthdays
At the start of a birthday, the bot mentions the room and reacts with 3 to 6 random celebratory emoji (🎉, 🎈, 🍺, …):
> 🎉 @room, it's [marty](https://matrix.to/#/@marty:example.org)'s birthday! 🎉

During the birthday, when the birthday person posts a message or someone mentions them (as clients do when linking them,
not just writing their name), the bot answers with a random
[chat effect](https://github.com/element-hq/element-web/blob/develop/apps/web/src/effects/index.ts) of Element (Web and
Desktop), at most once an hour per room: confetti 🎉, fireworks 🎆, rainfall 🌧️, snowfall ❄️, space invaders 👾 or hearts
💝. The message has the effect's message type, e.g. `nic.custom.confetti`, so that Element shows the effect to everyone
who has the room open. Other clients, including Element X, show the emoji.

## Storage
The entries are stored per room in `plugins/dates/dates.json`, as plain JSON (`dates`), the reminders posted for today's
entries separately (`reminded`):
```json
{
  "dates": {
    "version": 2,
    "rooms": {
      "!room:example.org": {
        "dates": {
          "towel_day": {"date": "2030-05-25", "description": "Don't forget your towel", "added_by": "@arthur:example.org", "added": "2026-12-08T22:00:00+01:00"},
          "elevenses": {"date": "2030-05-25T11:00:00+02:00"},
          "hobbit_day": {"date": "--09-22", "yearly": true}
        },
        "birthdays": {
          "@marty:example.org": {"date": "1968-06-12"}
        }
      }
    }
  },
  "reminded": {
    "!room:example.org": {"dates": {"elevenses": {"occurrence": "2030-05-25T11:00:00+02:00", "stage": "day"}}}
  }
}
```
Dates are stored as `YYYY-MM-DD` without a time of day, with one as ISO 8601 with their UTC offset, yearly dates and
birthdays without a year as `--MM-DD`. Data of earlier versions (`stored_dates`) is converted when the plugin first reads
its data, after saving a backup as `plugins/dates/dates.json.bak.{YYYYmmdd-HHMMSS}`, and logged as
`dates: migrated {n} of {total} dates and birthdays to the storage format of version 2`. Earlier versions can't read the
new format.

## External Requirements
- [dateparser](https://pypi.org/project/dateparser/) to allow for almost arbitrary input format of dates