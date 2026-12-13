Plugin: pick
===
Pick a random item from a given list of items.  
Ported from Hydralisk/Pyrate. Original author: [Dingo](https://matrix.to/#/@dingo:pack.rocks).

## Commands

### pick
Usage: `!pick <list of items> [:<message to add to result>]`  
Pick an item from the list and respond with a random or the supplied message.  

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

Example: pick between two options and place the pick at a certain place in the response (`%s`, `%S` in upper case)  
`!pick , not: the cake is %s a lie`
> the cake is **not** a lie

Some texts name the sender (`%u` in the given message as well) or the room (`%c`):
`!pick nose`
> Eeeew! Marty, do that somewhere private!

Example: pick a number from a range (`start..stop`, optionally with a step: `start..stop;step`)  
`!pick 1..6`
> The answer is **4**.

## Configuration
- none

## External Requirements
- none
