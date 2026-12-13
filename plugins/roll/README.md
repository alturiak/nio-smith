Plugin: roll
===
Roll one or more dice. The trigger is 'roll'.  
Ported from Hydralisk/Pyrate. Original author: [Dingo](https://matrix.to/#/@dingo:pack.rocks).

## Commands
### roll
Roll some dice.
Usage: `!roll <number of dice>d<sides of dice> [comment]`  
Anything after the dice is ignored, e.g. `!roll 1d20 for initiative`.

Example: roll one six-sided dice  
`!roll 1d6`
> **Result:** 4

Example: roll two six-sided dice and add 3 (`-` subtracts)  
`!roll 2d6+3`
> **Result:** 12  (3 + 6)

Example: roll three eight-sided dice  
`!roll 3d8`
> **Result:** 13  (5 + 4 + 4)

Example: invalid input  
`!roll abc`
> Malformed argument! Use 1d6, 3d10 etc.

## Configuration
- none

## External Requirements
- none
