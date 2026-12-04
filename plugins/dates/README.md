Plugin: dates
===
Add dates-plugin to store dates and birthdays. Post reminders/birthday wishes at the start of the day and at the 
actual time of the event. All entries and posted reminders are **room-specific**.

Almost any common format (and language) may be used to enter the date:
  - Generic parsing of dates in over 200 language locales plus numerous formats in a language agnostic fashion.
  - Generic parsing of relative dates like: '1 min ago', '2 weeks ago', '3 months, 1 week and 1 day ago', 'in 2 days', 
    'tomorrow'.
  - Generic parsing of dates with time zones abbreviations or UTC offsets like: 'August 14, 2015 EST', 'July 4, 2013 
    PST', '21 July 2013 10:15 pm +0500'.

See [dateparser](https://pypi.org/project/dateparser/) for details.

Dates are shown one per line, with an emoji (📅 dates, 🎂 birthdays), their name, when they are and how long until them,
and their description, separated by ` · `. Dates without a time of day are shown without one, birthdays without the year
and with the birthday person's display name. Dates and birthdays of today or within the next 24 hours are bold, past
dates grey.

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

Example: `!date_add towel_day "2030-05-25 00:00" "Don't forget your towel"`  
Add a date called "towel_day" for 25.05.2030 at 00:00.
> Date towel_day added for 2030-05-25 (in 3 years).

Example: `!date_add start_of_unixtime "01.01.1970 00:00:00" The dawn of time`
Add a date called "start_of_unixtime" for 01.01.1970 at 00:00:00 with the description "The dawn of time"

Example: `!date_add marty "1968-06-12"`  
If the name is a user of the room, a birthday is stored instead, which the bot only confirms by reacting ✅. If one was
stored before, it answers `Birthday for @marty:example.org already stored as 1968-06-11, overwriting.`

Example: a name that is stored already  
`!date_add towel_day 2031-05-25`
> Error: date towel_day already exists:  
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel

A date that can't be parsed is answered with ``Invalid date. Usage: `date_add <name or username> <date> [description]` ``
and ❌, missing arguments with the usage and the examples above.

See [dateparser](https://pypi.org/project/dateparser/) for more information on accepted date formats.

### date_del
Usage: `!date_del <name or username>`  
Delete a date or birthday (PL: 50)

Example: `!date_del towel_day`  
The bot reacts to the command with ✅, or with ❌ if there's no such date.

### date_list
Usage: `!date_list`  
Display a list of all dates and birthdays of the current room: dates by their time, followed by birthdays by their next
occurrence

Example: `!date_list`
> **Dates of this room**  
> 📅 **second_breakfast · tomorrow 14:03 · in 23 h**  
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel  
> 🎂 **marty** · June 12 · in 6 months  
> *2 dates · 1 birthday*

The bot reacts with ❌ if there are no dates for the room.

### date_next
Usage: `!date_next`  
Display the next upcoming date for the current room, and the next birthday, which may be today

Example: `!date_next`
> 📅 **second_breakfast · tomorrow 14:03 · in 23 h**  
> 🎂 **marty** · June 12 · in 6 months

The birthday person is named, not linked, so that asking doesn't notify them. Birthdays on February 29 come up in leap
years. Without upcoming dates, the bot answers `No upcoming dates for this room.`, followed by the next birthday if there
is one, without any dates at all ``No dates stored. Try `date_add`.``

### date_show
Usage: `!date_show <name or username>`  
Display a specific date or birthday

Example: `!date_show towel_day`
> 📅 **towel_day** · 2030-05-25 · in 3 years · Don't forget your towel

Example: a birthday  
`!date_show marty`
> 🎂 **marty** · June 12 · in 6 months

An unknown name is answered with `Error: date unknown not found.`

## Automatic messages

### Reminders
At the start of the day of a date, the bot posts a reminder to the room it has been added in:
> ⏰ **towel_day** is today · Don't forget your towel

with the time, if the date has one (`⏰ **elevenses** is today · 11:00`), and when the time of the date is reached:
> 🔔 **towel_day** is now · Don't forget your towel

### Birthdays
At the start of a birthday, the bot mentions the room and reacts with 3 to 6 random celebratory emoji (🎉, 🎈, 🍺, …):
> 🎉 @room, it's [marty](https://matrix.to/#/@marty:example.org)'s birthday! 🎉

During the birthday, when the birthday person posts a message or someone mentions them, the bot answers with a random
[chat effect](https://github.com/element-hq/element-web/blob/develop/apps/web/src/effects/index.ts) of Element (Web and
Desktop), at most once an hour per room: confetti 🎉, fireworks 🎆, rainfall 🌧️, snowfall ❄️, space invaders 👾 or hearts
💝. The message has the effect's message type, e.g. `nic.custom.confetti`, so that Element shows the effect to everyone
who has the room open. Other clients, including Element X, show the emoji.

## External Requirements
- [dateparser](https://pypi.org/project/dateparser/) to allow for almost arbitrary input format of dates