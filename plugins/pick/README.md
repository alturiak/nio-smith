Plugin: pick
===
Pick a random item from a given list of items.  
Ported from Hydralisk/Pyrate. Original author: [Dingo](https://matrix.to/#/@dingo:pack.rocks).

## Commands

### pick
Usage: `pick <list of items> [:<message to add to result>]`  
Pick an item from the list and respond with a random or the supplied message.  

Example: simply pick between two options  
`pick python, java`
> Result: **python**

Without a message, the result is one of `The computer simulation recommends **{pick}**.`, `Result: **{pick}**`,
`The answer is **{pick}**.` and `Optimal choice: **{pick}**`, and one time in five one of the more absurd texts in
`pick.py`, e.g.:
> As God once put it: let there be **java**!

Example: pick between two options and respond with the given message  
`pick python, java: is the better programming language for my project`
> **python** is the better programming language for my project

Example: pick between two options and place the pick at a certain place in the response (`%s`, `%S` in upper case)  
`pick , not: python is %s useful`
> python is **not** useful

Example: pick a number from a range (`start..stop`, optionally with a step: `start..stop;step`)  
`pick 1..6`
> The answer is **4**.

## Configuration
- none

## External Requirements
- none
