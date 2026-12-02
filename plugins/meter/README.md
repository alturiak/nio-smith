Plugin: meter
===
Plugin to provide a simple, randomized meter

## Commands

### meter
Usage: `meter <target> <condition>`  
Make the bot respond with a meter from 0 to 10, gauging the target's condition-ness.

Example: measure alturiak's competence  
`meter alturiak competent`
> competent-o-Meter `▕███████░░░▏` 7/10 alturiak is **fairly** competent

The gauge fills up first: the bot posts an empty one (`competent-o-Meter ▕░░░░░░░░░░▏ measuring alturiak…`) and edits the
message every half a second until it shows the result. With the default of 5 edits (`animation_steps`), a 10/10 adds two blocks
with each of them, a 5/10 one. Levels below that need fewer edits.
If the homeserver has rate-limited the bot within the last minute, the result is posted right away, and a running
animation skips to it.

The comment is picked at random from several per level, many of them quotes of, or references to science fiction,
fantasy and games:
> competent-o-Meter `▕███████░░░▏` 7/10 **Good news, everyone!** alturiak is competent

The level is random, from 0 to 10, the gauge and level are coloured from green through yellow to red, and the target is
linked to the matching user of the room. Level 10 reads e.g.
`competent-o-Meter ▕██████████▏ 10/10 alturiak is the competentest of all! alturiak scores a perfect 10 on the competent-o-meter!! I bow to alturiak's competentness...`,
and one time in 1000 (or always for `special_items`) the level is 11:
> COMPETENT-o-Meter `▕██████████▏`💥 11/10 ALTURIAK FUCKEN COMPETENT

Example: without a condition  
`meter alturiak`
> Usage: `meter <target> <condition>`

## Configuration

This plugin allows configuration in `meter.yaml`:

- `room_list`: Optional list of rooms to enable meter on. Active on all rooms by default.
- `animation_steps`: Number of edits filling the gauge (default: 5), 0 posts the result right away. Each edit counts as a
  message for the homeserver's rate limit.
- `special_items`: Optional list of target and condition pairs that always trigger level 11, e.g.
  `[["it", "wimdy"]]` for `meter it wimdy`. Target and condition have to match exactly as typed, including case.

## External Requirements
- none