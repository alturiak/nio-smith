Plugin: meter
===
Plugin to provide a simple, randomized meter

## Commands

### meter
Usage: `meter <target> <condition>`  
Make the bot respond with a meter from 0 to 10, gauging the target's condition-ness.

Example: measure alturiak's competence  
`meter alturiak competent`
> competent-o-Meter ▐▓▓▓▓▓▓▓▒▒▒▌ 7/10 alturiak is **fairly** competent

The level is random, from 0 to 10, the gauge and level are coloured from green to red, and the target is linked to the
matching user of the room. Level 10 reads
`competent-o-Meter ▐▓▓▓▓▓▓▓▓▓▓▌ 10/10 alturiak is the competentest of all! alturiak scores a perfect 10 on the competent-o-meter!! I bow to alturiak's competentness...`,
and one time in 1000 (or always for `special_items`) the level is 11:
> COMPETENT-o-Meter ▐▓▓▓▓▓▓▓▓▓▓▌▓ 11/10 ALTURIAK FUCKEN COMPETENT

Example: without a condition  
`meter alturiak`
> Usage: `meter <target> <condition>`

## Configuration

This plugin allows configuration in `meter.yaml`:

- `room_list`: Optional list of rooms to enable meter on. Active on all rooms by default.
- `special_items`: Optional list of target and condition pairs that always trigger level 11, e.g.
  `[["it", "wimdy"]]` for `meter it wimdy`. Target and condition have to match exactly, including case. Targets
  matching a user of the room are replaced by a link to the user before the comparison, so they never match.

## External Requirements
- none