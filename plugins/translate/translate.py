from dataclasses import dataclass, field
from typing import Any

import aiohttp

from smith_api import CommandContext, EventContext, Message, Plugin, UpgradeContext, UserError, escape


@dataclass
class Config:
    """translate.yaml"""

    # the rooms the command is offered in, all if empty
    allowed_rooms: list[str] = field(default_factory=list)
    # the power level needed to enable and disable translations in a room, translating a single message needs none
    min_power_level: int = 50
    # the languages translated from, if the command doesn't name them
    default_source: list[str] = field(default_factory=lambda: ["any"])
    # the language translated to, if the command doesn't name it
    default_dest: str = "en"
    # translate both ways, if the command doesn't say
    default_bidirectional: bool = False


plugin = Plugin("translate", category="General", description="Provide translations of all room-messages via Google Translate", config=Config)


# Google Translate's endpoint for clients without an api key
TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
TRANSLATE_TIMEOUT_SECONDS = 20
# language codes Google Translate detects, which have another code in LANGUAGES
ALIASES = {"iw": "he"}

SYNTAX = "Syntax: `!translate [[bi] source_lang... dest_lang]`, or `!translate [dest_lang]` as a reply to a message"


def canonical(language: str) -> str:
    """A language code as compared, e.g. `zh-cn` for Google Translate's `zh-CN`, `he` for `iw`"""

    return ALIASES.get(language.lower(), language.lower())


async def google_translate(text: str, dest_lang: str) -> tuple[str, str]:
    """
    Translate a text with Google Translate, detecting its language
    :return: the translation, and the language detected, as returned by Google Translate
    """

    params = {"client": "gtx", "dt": "t", "sl": "auto", "tl": dest_lang}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TRANSLATE_TIMEOUT_SECONDS)) as session:
        # posted, as long texts don't fit into a url
        async with session.post(TRANSLATE_URL, params=params, data={"q": text}) as response:
            response.raise_for_status()
            data: Any = await response.json(content_type=None)
    # the translation comes in segments, one per sentence
    translated: str = "".join(segment[0] for segment in data[0] if segment and segment[0])
    return translated, str(data[2])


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


@plugin.command(rooms=lambda config: config.allowed_rooms)
async def translate(ctx: CommandContext, *languages: str):
    """
    `translate [[bi] source_lang... dest_lang]` - translate all messages from one or more source_lang to dest_lang

    Sent again, it disables translations. As a reply to a message, `translate [dest_lang]` translates only that message.
    """

    if ctx.event.reply_to:
        await translate_reply(ctx, ctx.event.reply_to, languages)
        return
    if await ctx.room.power_level(ctx.sender.id) < ctx.config.min_power_level:
        raise UserError(f"Required power level for command {ctx.command} not met")

    rooms_db: dict[str, dict[str, Any]] = await ctx.data.get("rooms_db") or {}
    if ctx.room.id in rooms_db:
        del rooms_db[ctx.room.id]
        await ctx.data.set("rooms_db", rooms_db)
        await ctx.reply("Translations disabled")
        return

    languages = tuple(language.lower() for language in languages)
    if len(languages) == 0:
        source_langs: list[str] = [canonical(language) for language in ctx.config.default_source]
        dest_lang: str = canonical(ctx.config.default_dest)
        bidirectional: bool = ctx.config.default_bidirectional
    elif languages[0] == "bi":
        if len(languages) != 3:
            raise UserError(SYNTAX)
        bidirectional = True
        source_langs = [languages[1]]
        dest_lang = languages[2]
    else:
        if len(languages) < 2:
            raise UserError(SYNTAX)
        bidirectional = False
        source_langs = list(languages[:-1])
        dest_lang = languages[-1]

    sources_valid: bool = (source_langs == ["any"] and not bidirectional) or all(language in LANGUAGES for language in source_langs)
    if dest_lang not in LANGUAGES or not sources_valid:
        raise UserError("Invalid language specified.")
    if bidirectional and (len(source_langs) != 1 or canonical(source_langs[0]) == canonical(dest_lang)):
        raise UserError("Bidirectional translations need two different languages.")
    rooms_db[ctx.room.id] = {"source_langs": source_langs, "dest_lang": dest_lang, "bidirectional": bidirectional}
    await ctx.data.set("rooms_db", rooms_db)
    if bidirectional:
        message = f"Bidirectional translations ({source_langs[0]}<=>{dest_lang}) enabled.  \n"
    else:
        message = f"Unidirectional translations ({str(source_langs)}=>{dest_lang}) enabled.  \n"
    message += "**ATTENTION**: *ALL* future messages in this room will be sent to Google Translate until disabled again."
    await ctx.reply(message)


async def translate_reply(ctx: CommandContext, event_id: str, languages: tuple[str, ...]):
    """Translate the message a command replies to, to the language given, or the default one"""

    if len(languages) > 1:
        raise UserError(SYNTAX)
    dest_lang: str = canonical(languages[0] if languages else ctx.config.default_dest)
    if dest_lang not in LANGUAGES:
        raise UserError("Invalid language specified.")
    original: Message | None = await ctx.room.read_message(event_id)
    if original is None or not original.body.strip():
        raise UserError("Can't read the message replied to.")

    try:
        translated, detected = await google_translate(original.body, dest_lang)
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError) as err:
        ctx.log.warning(f"Google Translate failed: {type(err).__name__}")
        raise UserError("Error in backend translation module.")
    if canonical(detected) == dest_lang:
        raise UserError(f"The message is in {LANGUAGES[dest_lang].capitalize()} already.")
    if not translated.strip() or translated.strip().casefold() == original.body.strip().casefold():
        raise UserError("Nothing to translate in the message.")
    await ctx.reply(escape(translated))


@plugin.on(Message)
async def translate_message(ctx: EventContext[Message]):
    """Translate a message in a room translations are enabled in, if its language matches the source languages"""

    rooms_db: dict[str, dict[str, Any]] = await ctx.data.get("rooms_db") or {}
    room_id: str = ctx.room.id
    settings: dict[str, Any] | None = rooms_db.get(room_id)
    if settings is None or (ctx.config.allowed_rooms and room_id not in ctx.config.allowed_rooms):
        return

    message: str = ctx.event.body
    if not message.strip():
        return
    source_langs: list[str] = [canonical(language) for language in settings["source_langs"]]
    dest_lang: str = settings["dest_lang"]

    try:
        translated, detected = await google_translate(message, dest_lang)
        detected = canonical(detected)
        if settings["bidirectional"]:
            if detected == canonical(dest_lang):
                translated, _ = await google_translate(message, settings["source_langs"][0])
            elif detected != source_langs[0]:
                return
        elif detected == canonical(dest_lang) or (source_langs != ["any"] and detected not in source_langs):
            return
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError) as err:
        ctx.log.warning(f"Google Translate failed: {type(err).__name__}")
        rooms_db = await ctx.data.get("rooms_db") or {}
        rooms_db.pop(room_id, None)
        await ctx.data.set("rooms_db", rooms_db)
        await ctx.reply("Error in backend translation module. Translations disabled.")
        return

    # nothing to translate, e.g. names or emoji
    if not translated.strip() or translated.strip().casefold() == message.strip().casefold():
        return
    await ctx.reply(escape(translated))
