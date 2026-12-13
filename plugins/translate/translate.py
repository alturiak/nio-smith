from dataclasses import dataclass, field
from re import sub
from typing import Any

from freetranslate.googletranslate import GoogleTranslate

from smith_api import CommandContext, EventContext, Message, Plugin, UpgradeContext, UserError


@dataclass
class Config:
    """translate.yaml"""

    # the rooms the command is offered in, all if empty
    allowed_rooms: list[str] = field(default_factory=list)
    # the power level needed for the command
    min_power_level: int = 50
    # the languages translated from, if the command doesn't name them
    default_source: list[str] = field(default_factory=lambda: ["any"])
    # the language translated to, if the command doesn't name it
    default_dest: str = "en"
    # translate both ways, if the command doesn't say
    default_bidirectional: bool = False


plugin = Plugin("translate", category="General", description="Provide translations of all room-messages via Google Translate", config=Config)


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the translation settings of an upgraded room to its replacement
    :return: messages about settings which couldn't be moved
    """

    rooms_db: dict[str, dict[str, Any]] = await ctx.data.get("rooms_db") or {}
    if old_room_id not in rooms_db:
        return []
    if new_room_id in rooms_db:
        return ["translate: both rooms have translation settings, the ones of the old room haven't been moved."]
    rooms_db[new_room_id] = rooms_db.pop(old_room_id)
    await ctx.data.set("rooms_db", rooms_db)
    return []


"""
roomsdb = {
    room_id: {
        "source_langs": ['any']
        "dest_lang": 'en'
        "bidirectional": False
    }
}
"""

LANGUAGES = {
    "af": "afrikaans",
    "sq": "albanian",
    "am": "amharic",
    "ar": "arabic",
    "hy": "armenian",
    "az": "azerbaijani",
    "eu": "basque",
    "be": "belarusian",
    "bn": "bengali",
    "bs": "bosnian",
    "bg": "bulgarian",
    "ca": "catalan",
    "ceb": "cebuano",
    "ny": "chichewa",
    "zh-cn": "chinese (simplified)",
    "zh-tw": "chinese (traditional)",
    "co": "corsican",
    "hr": "croatian",
    "cs": "czech",
    "da": "danish",
    "nl": "dutch",
    "en": "english",
    "eo": "esperanto",
    "et": "estonian",
    "tl": "filipino",
    "fi": "finnish",
    "fr": "french",
    "fy": "frisian",
    "gl": "galician",
    "ka": "georgian",
    "de": "german",
    "el": "greek",
    "gu": "gujarati",
    "ht": "haitian creole",
    "ha": "hausa",
    "haw": "hawaiian",
    "iw": "hebrew",
    "he": "hebrew",
    "hi": "hindi",
    "hmn": "hmong",
    "hu": "hungarian",
    "is": "icelandic",
    "ig": "igbo",
    "id": "indonesian",
    "ga": "irish",
    "it": "italian",
    "ja": "japanese",
    "jw": "javanese",
    "kn": "kannada",
    "kk": "kazakh",
    "km": "khmer",
    "ko": "korean",
    "ku": "kurdish (kurmanji)",
    "ky": "kyrgyz",
    "lo": "lao",
    "la": "latin",
    "lv": "latvian",
    "lt": "lithuanian",
    "lb": "luxembourgish",
    "mk": "macedonian",
    "mg": "malagasy",
    "ms": "malay",
    "ml": "malayalam",
    "mt": "maltese",
    "mi": "maori",
    "mr": "marathi",
    "mn": "mongolian",
    "my": "myanmar (burmese)",
    "ne": "nepali",
    "no": "norwegian",
    "or": "odia",
    "ps": "pashto",
    "fa": "persian",
    "pl": "polish",
    "pt": "portuguese",
    "pa": "punjabi",
    "ro": "romanian",
    "ru": "russian",
    "sm": "samoan",
    "gd": "scots gaelic",
    "sr": "serbian",
    "st": "sesotho",
    "sn": "shona",
    "sd": "sindhi",
    "si": "sinhala",
    "sk": "slovak",
    "sl": "slovenian",
    "so": "somali",
    "es": "spanish",
    "su": "sundanese",
    "sw": "swahili",
    "sv": "swedish",
    "tg": "tajik",
    "ta": "tamil",
    "te": "telugu",
    "th": "thai",
    "tr": "turkish",
    "uk": "ukrainian",
    "ur": "urdu",
    "ug": "uyghur",
    "uz": "uzbek",
    "vi": "vietnamese",
    "cy": "welsh",
    "xh": "xhosa",
    "yi": "yiddish",
    "yo": "yoruba",
    "zu": "zulu",
}


@plugin.command(rooms=lambda config: config.allowed_rooms, power_level=lambda config: config.min_power_level)
async def translate(ctx: CommandContext, *languages: str):
    """
    `translate [[bi] source_lang... dest_lang]` - translate text from one or more source_lang to dest_lang

    Sent again, it disables translations.
    """

    rooms_db: dict[str, dict[str, Any]] = await ctx.data.get("rooms_db") or {}
    if ctx.room.id in rooms_db:
        del rooms_db[ctx.room.id]
        await ctx.data.set("rooms_db", rooms_db)
        await ctx.reply("Translations disabled")
        return

    if len(languages) == 0:
        source_langs: list[str] = list(ctx.config.default_source)
        dest_lang: str = ctx.config.default_dest
        bidirectional: bool = ctx.config.default_bidirectional
    elif languages[0] == "bi":
        if len(languages) < 3:
            raise UserError("Syntax: `!translate [[bi] source_lang... dest_lang]`")
        bidirectional = True
        source_langs = [languages[1]]
        dest_lang = languages[2]
    else:
        if len(languages) < 2:
            raise UserError("Syntax: `!translate [[bi] source_lang... dest_lang]`")
        bidirectional = False
        source_langs = list(languages[:-1])
        dest_lang = languages[-1]

    if not (dest_lang in LANGUAGES.keys() and source_langs == ["any"] or all(elem in LANGUAGES.keys() for elem in source_langs)):
        raise UserError("Invalid language specified.")
    rooms_db[ctx.room.id] = {"source_langs": source_langs, "dest_lang": dest_lang, "bidirectional": bidirectional}
    await ctx.data.set("rooms_db", rooms_db)
    if bidirectional:
        message = f"Bidirectional translations ({source_langs[0]}<=>{dest_lang}) enabled.  \n"
    else:
        message = f"Unidirectional translations ({str(source_langs)}=>{dest_lang}) enabled.  \n"
    message += "**ATTENTION**: *ALL* future messages in this room will be sent to Google Translate until disabled again."
    await ctx.reply(message)


@plugin.on(Message)
async def translate_message(ctx: EventContext[Message]):
    """Translate a message in a room translations are enabled in, if its language matches the source languages"""

    rooms_db: dict[str, dict[str, Any]] = await ctx.data.get("rooms_db") or {}
    room_id: str = ctx.room.id
    settings: dict[str, Any] | None = rooms_db.get(room_id)
    if settings is None or (ctx.config.allowed_rooms and room_id not in ctx.config.allowed_rooms):
        return

    # Remove special characters before translation
    message = sub(r"[^A-z0-9\-\.\?!:\sÄäÜüÖö]+", "", ctx.event.body)
    # Replace line breaks by spaces as freetrans doesn't seem to handle them
    message = message.replace("\n", " ")
    googletrans = GoogleTranslate()

    try:
        ctx.log.debug(f"Detecting language for message: {message}")
        message_source_lang: str = await googletrans.detect(message)
    except Exception:
        del rooms_db[room_id]
        await ctx.data.set("rooms_db", rooms_db)
        await ctx.reply("Error in backend translation module. Translations disabled.")
        return

    if settings["bidirectional"]:
        languages: list[str] = [settings["source_langs"][0], settings["dest_lang"]]
        if message_source_lang in languages:
            languages.remove(message_source_lang)
            translated = (await googletrans.translate(message, languages[0])).translated_text
            await ctx.reply(translated)
    elif message_source_lang != settings["dest_lang"] and (settings["source_langs"] == ["any"] or message_source_lang in settings["source_langs"]):
        translated = (await googletrans.translate(message, settings["dest_lang"])).translated_text
        await ctx.reply(translated)
