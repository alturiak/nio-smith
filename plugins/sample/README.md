Plugin: sample
===
Collection of several sample commands to illustrate usage and maybe serve as a plugin template. The commands enabled 
by this plugin don't serve any actual purpose.

## Commands

### sample
Usage: `sample`  
A simple sample command, producing a simple sample output

### sample_store (Power Level: 50)
Usage: `sample_store <message to store>`  
Store a message persistently

### sample_read
Usage: `sample_read`  
Read the stored message

### sample_clear
Usage: `sample_clear`  
Clear the stored message

### sample_link_user
Usage: `sample_link_user <username>`  
Given a displayname, try to produce a userlink

### sample_reaction_test
Usage: `sample_reaction_test`  
Post a message and record reactions to this message

### sample_react
Usage: `sample_react`  
Post reactions to a command

### sample_buttons
Usage: `sample_buttons`  
Post a message offering two buttons: clicking 🅰️ posts who clicked it, 🅱️ removes both buttons

### sample_replace
Usage: `sample_replace`  
Post a message and edit it afterwards

### sample_add_command
Usage: `sample_add_command`  
Dynamically adds an active command `sample_remove_command`

### sample_remove_command
Usage: `sample_remove_command`  
Remove the command added by `sample_add_command`

### sample_sleep
Usage: `sample_sleep`  
Post a message, sleep for five seconds, then post another message. Commands of other plugins are executed meanwhile,
commands of this plugin (including another `sample_sleep`) wait until it's done.

### sample_send_image
Usage: `sample_send_image`  
Generate a small image and post it

### sample_fetch_image
Usage: `sample_fetch_image`  
Fetch a test image and post it

### sample_list_servers_on_room
Usage: `sample_list_servers_on_room`  
List servers on current room

### sample_count_rooms_for_server

Usage: `sample_count_rooms_for_server <server_name>`  
Post a count of rooms shared with users on a given server

### sample_link_users_per_server

Usage: `sample_link_users_per_server`  
List all users in the room by their homeserver

### sample_get_client

Usage: `sample_get_client`  
Sends a message using plugin.get_client() instead of the command's client

### sample_markdown

Usage: `sample_markdown`  
Post a message containing a markdown code block.

### sample_user
Usage: `sample_user`  
Respond with the mxid, displayname and power level of the user issuing the command

### sample_add_config
Usage: `sample_add_config`  
Define the configuration item `sample_add_config` at runtime and read it. The item has to be present in `sample.yaml`.

### sample_expandable_message
Usage: `sample_expandable_message`  
Send a message that can be expanded to view its full content

### sample_expandable_notice
Usage: `sample_expandable_notice`  
Send a notice that can be expanded to view its full content

### sample_read_config
Usage: `sample_read_config`  
Read the value `default_message` from the plugin configuration

### sample_test_message_delay
Usage: `sample_test_message_delay`  
Send 20 messages in quick succession to test the reaction to being ratelimited

## Configuration

Configuration options in `sample.yaml`

- `default_message`: a string to read from the configuration when the `sample_read_config` command is used (default: "this
  is the default message")

## External Requirements

- none
