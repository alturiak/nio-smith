Plugin: help
===
Automatically gather all allowed commands in a room and present them as a help menu.

## Commands

### help
Usage: `!help [name of a plugin]`  
Display all plugins valid for the room and their description, and the bot's version, with the number of commits since its
release and the latest commit if it runs newer code (`+5 (6b03953)`), and the Matrix client it runs on (matrix-nio or
matrix-rust-sdk, `matrix.backend`). If supplied with a plugin-name, display all commands 
of the plugin and their respective help texts. Commands are shown with the bot's command prefix (`command_prefix`).

Example: display the general help menu consisting of all plugins valid for the room  
`!help`
> **Available Plugins in this room**  
> use `!help <pluginname>` to get detailed help
>
> `dates`: Stores dates and birthdays, posts reminders  
> `echo`: A very simple Echo plugin  
> `help`: Provide helpful help  
> `roll`: Plugin to provide a simple, randomized !roll of dice
>
> *nio-smith v0.0.12 +5 (6b03953) on matrix-rust-sdk*

Example: display all commands of the plugin `dates` and their help texts, with the required power level if it isn't 0  
`!help dates`
> **Plugin dates**
>
> `!date`: Display the next upcoming date and birthday, or a specific date  
> `!date_add`: Add a date or birthday, optionally recurring yearly, monthly or weekly  
> `!date_del`: Delete a date or birthday  
> `!date_edit`: Change a date or birthday  
> `!date_list`: Display a list of all dates and birthdays  
> `!date_next`: Display the next upcoming date and birthday  
> `!date_show`: Display a specific date or birthday

Plugins with a `doc_url` link to their documentation after their name (`**Plugin dates** ([Documentation](…))`). If some
of the plugin's commands are restricted to other rooms, the list ends with
`Note: This plugin exposes additional commands which are restricted to other rooms.`

Example: a plugin that doesn't exist or isn't active in the room  
`!help flux_capacitor`
> Plugin not active (in this room), try `!help`

## External Requirements
- none