Plugin: translate
===
Provide translations of all room-messages via Google Translate (through its endpoint for clients without an api key,
which may stop working at any time).

## Commands

### translate
Usage: `!translate [[bi] source_lang... dest_lang]`  
Toggle translation of all following messages in the room via Google Translate.  

Example: Enable translation using default values (or disable active translation):  
`!translate`
> Unidirectional translations (['any']=>en) enabled.  
> **ATTENTION**: *ALL* future messages in this room will be sent to Google Translate until disabled again.

Sent again while translations are active, it answers `Translations disabled`.

Example: Bidirectional translation between german and english:  
`!translate bi de en`
> Bidirectional translations (de<=>en) enabled.  
> **ATTENTION**: *ALL* future messages in this room will be sent to Google Translate until disabled again.

Example: Unidirectional translation from german and english to japanese:  
`!translate de en ja`
> Unidirectional translations (['de', 'en']=>ja) enabled.  
> **ATTENTION**: *ALL* future messages in this room will be sent to Google Translate until disabled again.

Language codes are case-insensitive. An unknown language code (or `any` with `bi`) is answered with
`Invalid language specified.`, `translate bi` without exactly two languages with
``Syntax: `!translate [[bi] source_lang... dest_lang]` ``, and with the same language twice with
`Bidirectional translations need two different languages.`

## Automatic messages

### Translations
While translations are active, each message in one of the source languages is answered with its translation, e.g. with
`!translate bi de en`:

`Wo ist mein Handtuch? Keine Panik!`
> Where is my towel? No panic!

Messages whose translation doesn't differ from them, e.g. names or emoji, aren't answered. If the translation service
fails, the bot disables the translations and posts:
> Error in backend translation module. Translations disabled.

## Configuration
Sensible defaults can be provided in `translate.yaml`:  
- `allowed_rooms`: List of room-id the plugin is allowed to work in (if empty, all rooms are allowed)  
- `min_power_level`: minimum power level to activate translation (default: 50)
- `default_source`: list of default source language(s) to translate messages from,
if not specified when using `translate` (default: ['any'])  
- `default_dest`: default destination language to translate messages from, if not specified when using `translate` 
(default: en)  
- `default_bidirectional`: default to bidirectional translation, if not specified when using !translate (default: 
  False)  

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) for requests to Google Translate, which detects the language and
  translates
