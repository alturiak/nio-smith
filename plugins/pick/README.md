Plugin: pick
===
Pick a random item from a given list of items.  
Ported from Hydralisk/Pyrate. Original author: [Dingo](https://matrix.to/#/@dingo:pack.rocks).

## Commands

### pick
Usage: `!pick <item>, <item>, ... [: <message to add to result>]`  
Pick an item from the list and respond with a random or the supplied message. The message starts after the first colon
followed by a blank, so items like `10:30` are fine. Empty items, e.g. after a comma at the end, are ignored.  

Example: simply pick between two options  
`!pick African, European`
> Result: **European**

Without a message, the result is one of `The computer simulation recommends **{pick}**.`, `Result: **{pick}**`,
`The answer is **{pick}**.` and `Optimal choice: **{pick}**`, and one time in five one of the more absurd texts in
`pick.py`, e.g.:
> As God once put it: let there be **European**!

Example: pick between two options and respond with the given message  
`!pick Ghostbusters, Die Hard: is the best christmas movie`
> **Die Hard** is the best christmas movie

Example: pick between two options and place the pick at a certain place in the response. An empty item inserts
nothing, it's only picked with such a message  
`!pick , not: the cake is %s a lie`
> the cake is **not** a lie

Placeholders in the message:

| Placeholder | Replaced with                    |
|-------------|----------------------------------|
| `%s`        | the pick, in bold                |
| `%S`        | the pick, in bold and upper case |
| `%n`        | the pick                         |
| `%N`        | the pick in upper case           |
| `%u`        | the sender's name                |
| `%c`        | the room's name                  |

They're only replaced in the message: items and names containing them stay as they are.

Some of the bot's own texts name the sender or the room, too:
`!pick nose`
> Eeeew! Marty, do that somewhere private!

Example: pick a number from a range (`start..stop`, optionally with a step: `start..stop;step`)  
`!pick 1..6`
> The answer is **4**.

Ranges may be of any size, with numbers of up to 18 digits. Each number is as likely as an item of its own:
`!pick 1..9, x` picks `x` one time in ten. With zeros in front of the first number, all have at least as many digits:
`!pick 01..12`.

## Configuration
- none

## External Requirements
- none
