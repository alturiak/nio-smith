Plugin: cashup
===
**Deprecated:** this plugin is no longer developed and will be removed in a future release. It keeps working until
then, and logs a warning when it's loaded.

For a set of people who owe each other some money this plugin can settle expenses among this group.

Optionally it can be specified how much percentage of the over all expenses should be paid by each person.
If not specified the expenses are distributed equally.

This plugin is maintained by [JimmyPesto](https://github.com/JimmyPesto/nio-smith).

## Commands

### cashup
Usage: `!cashup`   
Settle all recorded expenses among the previously registered group

Example: `!cashup`
> **Result of group cashup**:  
> bob owes alice 4.00€

The expenses are reset afterwards. If nobody owes anything, the bot answers `No balancing of expenses needed.`, without a
group `No cashup possible because there was no group registered for this room.`

### cashup-add-expense or cashup-ae
Usage: `!cashup-add-expense <user-name> <expense-value>[€/$]` or `!cashup-ae <user-name> <expense-value>[€/$]` [optional]   
Adds a new expense for the given user-name. If a users display name was registered before, this user can add expenses for himself without specifying a `<user-name>`.

Examples:
* `!cashup-add-expense AnyName 10€` adds 10 expense for a user registered as `AnyName` 
* `!cashup-add-expense AnyName 10` adds 10 expense for a user registered as `AnyName` 
* `!cashup-add-expense 10€` adds 10 expense for a user registered with his matrix display name  

Example: `!cashup-ae alice 10€`
> Successfully added 10.00€ expense for alice!

Example: a name that isn't registered, or no value  
`!cashup-ae carol 5`
> You need to provide a previously registered user-name and expense value:  
> `cashup-add-expense <user-name> <expense-value>[€/$/etc.] [comment]` [optional]

### cashup-register
Usage: `!cashup-register <user-name1> [<user1-percentage>]; <user-name2> [<user2-percentage>]; [...]` [optional]  
Initializes all group members for sharing expenses. You need to register at least two users separated by a ";" sign. If there is already a group registered for this room, a regular `cashup` will be done before overwriting the old entries in the database. It is recommended to register users based on their display name so useres can add expenses for them selfes without having to write their name.

Examples:  
* `!cashup-register A; B;` A and B split expenses evenly
* `!cashup-register A 0.2; B 0.8;` A pays 20%, B pays 80%

Example: `!cashup-register alice; bob;`
> Successfully registered a new group:

> **Group**: splits_evenly: True,  
> alice spend 0.00€  
> bob spend 0.00€

Example: `!cashup-register alice 0.2; bob 0.8;`
> Successfully registered a new group:

> **Group**: splits_evenly: False,  
> alice spend 0.00€ and will pay 20.0% of the over all cost  
> bob spend 0.00€ and will pay 80.0% of the over all cost

If the room has a group already, the bot first answers
`There is already a group registered for this room. I will do a quick cashup so no data will be lost when registering the new group.`
and posts the result of `cashup`. Percentages not adding up to 1 are answered with
`The sum of all percentage values shall be exactly 1! Registration of group failed...`, other invalid input with:
> You need to register at least two users:  
> `cashup-register <user-name1> [<user1-percentage>]; <user-name2> [<user2-percentage>]; ...` [optional]  
> examples:  
> `cashup-register A 0.2; B 0.8;` A pays 20%, B pays 80% or `cashup-register A; B;` to split expenses evenly

### cashup-print or cashup-p
Usage: `!cashup-print` or `!cashup-p`  
Prints the current room state (for debuging).

Example: `!cashup-p`
> **Group**: splits_evenly: True,  
> alice spend 12.00€  
> bob spend 4.00€

Without a group, the bot answers `No data to read!`.

## Configuration
Configuration options in `cashup.yaml`  
- `currency_sign`: A string containing the currency sign of your local currency (eg:"€","$"). Default value: "€"

## External Requirements
- none
