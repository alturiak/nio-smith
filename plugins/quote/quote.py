from nio import AsyncClient, UnknownEvent
from core.plugin import Plugin
import time
import random
import re
from shlex import split
from sys import maxsize

import logging

logger = logging.getLogger(__name__)

quote_attributes: list[str] = ["user", "members"]
"""valid attributes to select quotes by"""

current_version: int = 2
plugin = Plugin(
    "quote",
    "General",
    "Store (more or less) funny quotes and access them randomly or by search term",
)


def setup():
    """
    Register commands and hooks
    :return:
    """

    plugin.add_config("manage_quote_rooms", default_value=[], is_required=False)
    plugin.add_command(
        "quote",
        quote_command,
        "Post quotes, either randomly, by id, or by search string",
    )
    plugin.add_command("quote_add", quote_add_command, "Add a quote")
    plugin.add_command(
        "quote_stats",
        quote_stats_command,
        "Display various stats about the currently stored quotes",
    )

    plugin.add_command(
        "quote_del",
        quote_delete_command,
        "Delete a quote (can be restored)",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_restore",
        quote_restore_command,
        "Restore a quote",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_replace",
        quote_replace_command,
        "Replace a specific quote with the supplied text - destructive, can not be reverted",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_replace_nick",
        quote_replace_nick_command,
        "Replace a nickname in *ALL QUOTES* with another nickname - destructive, " "can not be reverted. USE WITH CAUTION!",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_command(
        "quote_del_annotations",
        quote_del_annotations_command,
        "Remove all annotations from a specific quote",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_command(
        "quote_links",
        quote_links_command,
        "Toggle automatic nickname linking",
        power_level=100,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_links_fuzzy",
        quote_fuzzy_matching,
        "Toggle fuzzy matching for nick linking",
        power_level=100,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_upgrade",
        upgrade_quotes,
        "Upgrade all Quotes to the most recent version",
        power_level=100,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_hook("m.reaction", quote_add_reaction)


def escape(text: str) -> str:
    """
    Escape text for a quote's message, so that neither HTML nor markdown in it are rendered
    :param text: the text as stored
    :return: the text, to be converted with markdown
    """

    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]])", r"\\\1", text)


def split_terms(text: str) -> list[str]:
    """
    Split search terms at spaces, keeping "quoted substrings" together
    :param text: the search terms
    :return: the single terms, split at spaces only if the quotes aren't balanced, e.g. by an apostrophe in "don't"
    """

    try:
        return split(text)
    except ValueError:
        return text.split()


class ParseError(Exception):
    """A quote's text which couldn't be parsed, with the message for the user"""


class QuoteLine:
    def __init__(self, message: str, nick: str | None = None, message_type: str = "message"):
        """
        A specific line of a quote
        :param message: the actual message
        :param nick: the person's nickname
        :param message_type: type of the quote, currently either "message", "action" or "annotation"
        """

        self.nick: str = nick
        self.message: str = message
        self.message_type: str = message_type

    def match(self, search_term: str) -> bool:
        """
        Check contents of a QuoteLine for a case-insensitive match to the given search_term. The match may be either in
        nickname or message text
        :param search_term:
        :return:    True, if a match to search_term has been found
                    False otherwise
        """
        return (self.nick and search_term.lower() in self.nick.lower()) or search_term.lower() in self.message.lower()


class Quote:
    def __init__(
        self,
        quote_type: str = "local",
        text: str = "",
        url: str = "",
        channel: str = "",
        mxroom: str = "",
        user: str = "",
        mxuser: str = "",
        date: float | None = None,
        lines: list[QuoteLine] | None = None,
        quote_id: str = "",
    ):
        """
        A textual quote and all its parameters
        :param quote_type: type of the quote (local, remote)
        :param text: the actual text of the local quote, usually a single line or a conversation in multiple lines
        :param url: an url to a remote quote
        :param channel: (legacy) IRC-channel name, room-Name for Quotes added in matrix
        :param mxroom: matrix room id
        :param user: (legacy) IRC-username of the user who added the quote
        :param mxuser: matrix username of the user who added the quote
        :param lines: text of the quote in separate lines
        """

        self.id: str = quote_id
        """id of the quote, automatically set to currently highest id + 1"""
        self.type: str = quote_type
        self.text: str = text
        self.url: str = url
        self.date: float = time.time() if date is None else date
        self.chan: str = channel
        self.mxroom: str = mxroom
        self.user: str = user
        self.mxuser: str = mxuser
        self.version: int = current_version
        self.lines: list[QuoteLine] = lines if lines is not None else []

        self.deleted: bool = False
        """Flag to mark a quote as deleted"""

        self.rank: int = 0
        """rank of the quote, used to be the number of times the quote has been displayed"""

        self.reactions: dict[str, int] = {}
        """Dict of reactions (emoji) and their respective counts a quote has received"""

        self.members: list[str] = []
        """List of people participating in the quote"""

    async def set_id(self) -> str:

        quotes = await plugin.read_data("quotes")
        quote_id: str
        if quotes:
            quote_id = str(max(list(map(int, quotes.keys()))) + 1)
        else:
            quote_id = str(1)

        self.id = str(quote_id)
        return str(quote_id)

    async def display_text(self, command) -> str:
        """
        Build the default textual representation of a randomly called quote
        :return: the textual representation of the quote
        """

        quote_text: str = ""
        if self.get_version() < 2:
            quote_text = self.text
            """pre nick-detection cleanup"""
            quote_text = quote_text.replace("<@", "<")
            quote_text = quote_text.replace("<+", "<")

            """try to find nicknames"""
            p = re.compile(r"<(\S+)>")
            nick_list: list[str] = p.findall(quote_text)

            """replace problematic characters with their html-representation"""
            quote_text = quote_text.replace("<", "&lt;")
            quote_text = quote_text.replace(">", "&gt;")
            quote_text = quote_text.replace("`", "&#96;")

            """matrix allows us to display quotes as multiline-messages :)"""
            quote_text = quote_text.replace(" | ", "  \n")

            """optionally replace nicknames by userlinks"""
            if await plugin.read_data("nick_links"):
                nick: str
                nick_link: str
                for nick in nick_list:
                    if nick_link := await plugin.link_user(
                        command.client,
                        command.room.room_id,
                        nick,
                        strictness="fuzzy",
                        fuzziness=55,
                    ):
                        quote_text = quote_text.replace(f"&lt;{nick}&gt;", nick_link)

        else:
            nick_links: bool = bool(await plugin.read_data("nick_links"))
            nick_links_fuzzy: bool = bool(await plugin.read_data("nick_links_fuzzy"))
            line: QuoteLine
            for line in self.lines:
                if line.message_type == "message" or line.message_type == "action":
                    message: str = escape(line.message)
                    line_nick: str = line.nick or ""
                    # link_user() returns the nick unchanged if it doesn't match a member of the room
                    nick: str = line_nick
                    if nick_links and nick_links_fuzzy:
                        nick = await plugin.link_user(command.client, command.room.room_id, line_nick, strictness="fuzzy", fuzziness=80)
                    elif nick_links:
                        nick = await plugin.link_user(command.client, command.room.room_id, line_nick)
                    linked: bool = nick != line_nick
                    if not linked:
                        nick = escape(line_nick)

                    if line.message_type == "action":
                        quote_text += f"\\* {nick} {message}  \n"
                    elif linked:
                        quote_text += f"{nick} {message}  \n"
                    else:
                        quote_text += f"&lt;{nick}&gt; {message}  \n"

                elif line.message_type == "annotation":
                    # escaped brackets inside keep it from becoming a link
                    quote_text += f"[{escape(line.message)}]  \n"

        return f"**Quote {self.id}**:  \n{quote_text}"

    async def match(self, search_terms: list[str]) -> bool:
        """
        Check if the quote matches a list of search terms
        :param search_terms: list of search terms
        :return:    True, if it matches
                    False, if it does not match
        """

        search_term: str
        quote_line: QuoteLine
        for search_term in search_terms:
            for quote_line in self.lines:
                if quote_line.match(search_term):
                    break

            else:
                return False

        return True

    async def quote_add_reaction(self, reaction: str):
        """
        Add a reaction to a quote
        :param reaction: the reaction that should be added to the quote
        :return:
        """

        if reaction in self.reactions.keys():
            self.reactions[reaction] += 1
        else:
            self.reactions[reaction] = 1

    async def del_annotations(self):
        """

        :return:
        """

        line: QuoteLine
        self.lines = [line for line in self.lines if line.message_type != "annotation"]

    def get_version(self) -> int:
        """
        Returns the current version of the quote
        :return: current version of the quote
        """

        try:
            return self.version
        except AttributeError:
            return 0

    def upgrade(self):
        """
        Upgrade a quote to the most recent version
        :return:
        """

        # Version 0 to current
        if self.get_version() < current_version:
            self.convert_string_to_quote_lines()
            if self.lines and len(self.lines) > 0:
                self.version = current_version
                return True
            else:
                return False

    def convert_string_to_quote_lines(self):
        """
        Convert the textual quote string to separate lines
        :return:
        """

        # split text into lines
        full_lines: list[str] = re.split("\r\n?|\n| [|] ", self.text)
        quote_lines: list[QuoteLine] = []

        for line in full_lines:
            nick: str | None
            message: str
            message_type: str

            if line != "":
                if line[0] == "*":
                    message_type = "action"
                    nick = line.split(" ")[1]
                    message = " ".join(line.split(" ")[2:])
                elif re.match(r"^\[.*]$", line):
                    message_type = "annotation"
                    nick = None
                    message = line[1:-1]
                else:
                    message_type = "message"
                    nick = line.split(" ")[0].replace("<", "").replace(">", "")
                    message = " ".join(line.split(" ")[1:])

                quote_lines.append(QuoteLine(message, nick=nick, message_type=message_type))

        self.lines = quote_lines


class TrackedQuote:
    def __init__(self, event_id: str, quote_id: str, timestamp: float | None = None):
        """
        A tracked quote, consisting of event, quote and timestamp to allow for tracking reactions
        :param event_id: the event_id of the message used by the bot to post the quote
        :param quote_id: the id of the quote
        :param timestamp: the timestamp of when the quote was posted to allow removing outdated event_ids
        """
        self.event_id: str = event_id
        self.quote_id: str = quote_id
        self.timestamp: float = time.time() if timestamp is None else timestamp

    async def is_expired(self, max_age: float):
        """
        Check if the TrackedQuote is older than max_age
        :param max_age: the maximum age in seconds a TrackedQuote may have
        :return:    True, if the quote is older than max_age
                    False, if it is not older than max_age
        """

        if self.timestamp < time.time() - max_age:
            return True
        else:
            return False


async def quote_command(command):
    """
    Display a quote, either randomly selected or by specific id, search terms or attributes
    add the event id to tracked_quotes to allow for tracking reactions
    :param command:
    :return: -
    """

    """Load all active (quote.deleted == False) quotes"""
    quotes: dict[str, Quote] = await plugin.read_data("quotes") or {}
    quotes = dict(filter(lambda item: not item[1].deleted, quotes.items()))
    if not quotes:
        await plugin.respond_notice(command, "Error: no quotes stored")
        return False

    quote_id: str
    quote_object: Quote

    if len(command.args) == 0:
        """no id or search term supplied, randomly select a quote"""
        quote_id, quote_object = random.choice(list(quotes.items()))
        await post_quote(command, quote_object)

    elif len(command.args) == 1 and command.args[0].isdigit():
        """specific quote requested by id"""
        if quote_object := await find_quote_by_id(quotes, str(command.args[0])):
            await post_quote(command, quote_object)
        else:
            await plugin.respond_notice(command, f"Quote {command.args[0]} not found")

    else:
        """Find quote by search term"""

        terms: list[str]
        match_id: int
        match_index: int
        total_matches: int

        if command.args[-1].isdigit():
            """check if a specific match is requested"""
            # list of search terms, keeping quoted substrings
            terms = split_terms(" ".join(command.args[:-1]))
            match_id = int(command.args[-1])
        else:
            terms = split_terms(" ".join(command.args))
            match_id = 0

        try:
            (
                quote_object,
                match_index,
                total_matches,
            ) = await find_quote_by_search_term(quotes, terms, match_id)
            await post_quote(command, quote_object, match_index, total_matches)
        except TypeError:
            await plugin.respond_notice(command, f"No quote found matching {terms}")


async def post_quote(command, quote_object: Quote, match_index: int = -1, total_matches: int = -1):
    """
    Post a given quote to the room, storing the event id for later tracking
    :param command:
    :param quote_object: the quote to be posted
    :param match_index: index of the quote in matching quotes if found by search term
    :param total_matches: number of total matches if found by search term
    :return:
    """

    if match_index != -1:
        event_id: str = await plugin.respond_message(
            command,
            f"{await quote_object.display_text(command)}  \nMatch {match_index} of {total_matches}",
            mention_users=False,
        )
    else:
        event_id: str = await plugin.respond_message(command, f"{await quote_object.display_text(command)}", mention_users=False)

    for reaction in quote_object.reactions.keys():
        await plugin.send_reaction(command.client, command.room.room_id, event_id, reaction)

    """store the event id of the message to allow for tracking reactions to the last 100 posted quotes"""
    tracked_quotes: list[TrackedQuote]
    try:
        tracked_quotes = await plugin.read_data("tracked_quotes")
        if not tracked_quotes:
            tracked_quotes = []
        while len(tracked_quotes) > 100:
            tracked_quotes.pop()
        tracked_quote = TrackedQuote(event_id, quote_object.id)
        tracked_quotes.insert(0, tracked_quote)
        await plugin.store_data("tracked_quotes", tracked_quotes)
    except KeyError:
        await plugin.store_data("tracked_quotes", [TrackedQuote(event_id, quote_object.id)])


async def find_quote_by_search_term(quotes: dict[str, Quote], terms: list[str], match_id: int = 0) -> tuple[Quote, int, int] | None:
    """
    Search for a matching quote by search terms
    :param quotes: Dict of quotes
    :param terms: search terms the quotes must match
    :param match_id: optionally provide a number to return the n'th match to the search terms
    :return:    If a quote has been found:
                Tuple of
                    the quote that has been found
                    the index of the search result
                    the total search results
    """

    matching_quotes: list[Quote] = []

    for quote_id, quote_object in quotes.items():
        if await quote_object.match(terms):
            matching_quotes.append(quote_object)

    if matching_quotes:
        if int(match_id) != 0 and match_id <= len(matching_quotes):
            return matching_quotes[match_id - 1], match_id, len(matching_quotes)
        else:
            match_index: int = random.randint(1, len(matching_quotes))
            return matching_quotes[match_index - 1], match_index, len(matching_quotes)
    else:
        return None


async def find_quote_by_id(quotes: dict[str, Quote], quote_id: str) -> Quote | None:
    """
    Find a quote by its id
    :param quotes: The dict containing all current quotes
    :param quote_id: the id of the quote to find
    :return: the Quote that has been found, None otherwise
    """
    try:
        quote_object: Quote = quotes[quote_id]
        return quote_object
    except KeyError:
        return None


async def quote_add_command(command):
    """
    Add a new quote
    :param command:
    :return:
    """

    if len(command.args) > 0:
        try:
            quote: Quote = await quote_add_or_replace(command)
        except ParseError as err:
            await plugin.respond_notice(command, str(err))
            return
        await plugin.respond_notice(command, f"Quote {quote.id} added")
    else:
        await plugin.respond_notice(command, "Usage: quote_add <quote_text>")


async def quote_replace_command(command):
    """
    Replace a quote
    :param command:
    :return:
    """

    if len(command.args) > 2 and re.match(r"\d+", command.args[0]) and command.args[0] in (await plugin.read_data("quotes") or {}):

        if not await plugin.backup_data():
            await plugin.respond_notice(command, f"Error creating backup file, quote not replaced.")
            return

        old_quote_text: str = await (await plugin.read_data("quotes"))[command.args[0]].display_text(command)
        try:
            quote: Quote = await quote_add_or_replace(command, command.args[0])
        except ParseError as err:
            await plugin.respond_notice(command, str(err))
            return
        await plugin.respond_notice(
            command,
            f"{await quote.display_text(command)}",
            expanded_message=f"**Old:**  \n{old_quote_text}  \n\n",
        )
    else:
        await plugin.respond_notice(command, "Usage: `quote_replace <quote_id> <quote_text>`")


async def quote_add_or_replace(command, quote_id: str = "0") -> Quote | None:
    """

    :param command:
    :param quote_id: optional quote_id to replace an existing quote
    :return: added quote_object or None
    :raises ParseError: if the quote's text can't be parsed
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        quotes = {}

    quote_text: str = ""
    new_quote: Quote

    # try to guess formatting
    if command.command.find("\n") == -1:
        # assume irc-formatting if there are no line breaks
        quote_text: str
        if quote_id != "0":
            quote_text = " ".join(command.args[1:])
        else:
            quote_text = " ".join(command.args)
        new_quote: Quote = Quote("local", text=quote_text, mxroom=command.room.room_id)
        await new_quote.set_id()
        new_quote.convert_string_to_quote_lines()

    else:
        # assume matrix c&p where nickname and actual message are on two separate lines
        # strip command name and the id of the quote to replace, each followed by a space or the line break
        text: str = re.sub(r"^\S+[ \t]*\n?", "", command.command, count=1)
        if quote_id != "0":
            text = re.sub(rf"^{re.escape(quote_id)}[ \t]*\n?", "", text, count=1)
        lines: list[str] = text.rstrip().split("\n")
        index: int = 0
        quote_lines: list[QuoteLine] = []
        while index < len(lines):
            if re.match(r"^\[.*]$", lines[index]):
                # this is an annotation
                quote_lines.append(QuoteLine(lines[index][1:-1], message_type="annotation"))
                index += 1
            elif index + 1 < len(lines):
                quote_lines.append(QuoteLine(lines[index + 1], nick=lines[index]))
                quote_text += f"<{lines[index]}> {lines[index+1]} | "
                index += 2
            else:
                raise ParseError(f"Error: the nickname in line {index + 1} has no message, quote not {'replaced' if quote_id != '0' else 'added'}")
        quote_text = quote_text.rstrip(" | ")
        new_quote = Quote("local", text=quote_text, mxroom=command.room.room_id, lines=quote_lines)
        await new_quote.set_id()

    if quote_id == "0":
        quotes[new_quote.id] = new_quote
        await plugin.store_data("quotes", quotes)
        return quotes[new_quote.id]
    else:
        quotes[quote_id].lines = new_quote.lines
        quotes[quote_id].text = new_quote.text
        await plugin.store_data("quotes", quotes)
        return quotes[str(quote_id)]


async def quote_delete_command(command):
    """
    Handle the command to delete a quote (sets quote.deleted-flag to True)
    :param command: Command containing the delete_command
    :return:
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        quotes = {}

    if len(command.args) > 1:
        await plugin.respond_notice(command, f"Usage: quote_delete <quote_id>")

    elif len(command.args) == 1 and command.args[0].isdigit():
        quote_id: str = str(command.args[0])
        try:
            if not quotes[quote_id].deleted:
                quotes[quote_id].deleted = True
                await plugin.store_data("quotes", quotes)
                await plugin.respond_notice(command, f"Quote {quote_id} deleted")
            else:
                await plugin.respond_notice(command, f"Quote {quote_id} is already deleted")
        except KeyError:
            await plugin.respond_notice(command, f"Quote {quote_id} not found")
    else:
        await plugin.respond_notice(command, f"Usage: quote_delete <id>")


async def quote_restore_command(command):
    """
    Handle the command to restore a quote (sets the quote.deleted-flag to False)
    :param command: Command containing the restore_command
    :return:
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        quotes = {}

    if len(command.args) > 1:
        await plugin.respond_notice(command, f"Usage: quote_restore <quote_id>")

    elif len(command.args) == 1 and command.args[0].isdigit():
        quote_id: str = str(command.args[0])
        try:
            if quotes[quote_id].deleted:
                quotes[quote_id].deleted = False
                await plugin.store_data("quotes", quotes)
                await plugin.respond_notice(command, f"Quote {quote_id} restored")
            else:
                await plugin.respond_notice(command, f"Quote {quote_id} isn't deleted")
        except KeyError:
            await plugin.respond_notice(command, f"Quote {quote_id} not found")
    else:
        await plugin.respond_notice(command, f"Usage: quote_restore <id>")


async def quote_del_annotations_command(command):
    """

    :param command:
    :return:
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        quotes = {}

    if len(command.args) == 1 and command.args[0].isdigit():
        quote_id: str = str(command.args[0])
        if quote_id not in quotes:
            await plugin.respond_notice(command, f"Quote {quote_id} not found")
            return
        if not await plugin.backup_data():
            await plugin.respond_notice(command, f"Error creating backup file, quote not edited.")
            return
        try:
            old_quote_text: str = await (await plugin.read_data("quotes"))[quote_id].display_text(command)
            await quotes[quote_id].del_annotations()
            await plugin.store_data("quotes", quotes)
            await plugin.respond_message(
                command, f"{await quotes[quote_id].display_text(command)}", expanded_message=f"**Old:**  \n{old_quote_text}  \n\n", mention_users=False
            )
        except KeyError:
            await plugin.respond_notice(command, f"Quote {quote_id} not found")
    else:
        await plugin.respond_notice(command, f"Usage: quote_del_annotations <id>")


async def quote_links_command(command):
    """
    Toggle linking of nicknames on or off
    :param command:
    :return:
    """

    await plugin.store_data("nick_links", not await plugin.read_data("nick_links"))

    await plugin.respond_notice(command, f"Nick linking: {await plugin.read_data('nick_links')}")


async def quote_fuzzy_matching(command):
    """
    Toggle fuzzy matching on or off
    :param command:
    :return:
    """

    await plugin.store_data("nick_links_fuzzy", not await plugin.read_data("nick_links_fuzzy"))

    await plugin.respond_notice(
        command,
        f"Fuzzy matching for nick linking: {await plugin.read_data('nick_links_fuzzy')}",
    )


async def quote_stats_command(command):
    """
    Display various stats about the currently stored quotes
    :param command:
    :return:
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        await plugin.respond_notice(command, "Error: no quotes stored")
        return

    quote_count: int = len(quotes)
    quote_max: int = max(list(map(int, quotes.keys())))
    quote_nicks: dict[str, list[str]] = {}
    quote_shortest: tuple[str, int] = ("0", maxsize)
    quote_longest: tuple[str, int] = ("0", 0)
    quote_max_reactions: tuple[str, int] = ("0", 0)
    quote_highest_rank: tuple[str, int] = ("0", 0)

    if len(command.args) == 1 and command.args[0] == "full":
        full_output: bool = True
    else:
        full_output: bool = False

    quote: Quote
    line: QuoteLine
    for quote in quotes.values():
        if not quote.deleted:
            quote_length: int = 0

            for line in quote.lines:
                quote_length += len(line.message)
                if line.nick is not None:
                    if line.nick in quote_nicks.keys():
                        if quote.id not in quote_nicks[line.nick]:
                            quote_nicks[line.nick].append(quote.id)
                    else:
                        quote_nicks[line.nick] = [quote.id]

            if quote_length > quote_longest[1]:
                quote_longest = (quote.id, quote_length)
            if quote_length < quote_shortest[1]:
                quote_shortest = (quote.id, quote_length)
            if sum(quote.reactions.values()) > quote_max_reactions[1]:
                quote_max_reactions = (quote.id, len(quote.reactions))
            if quote.rank > quote_highest_rank[1]:
                quote_highest_rank = (quote.id, quote.rank)

    stats_message: str = (
        f"**Total Quotes:** {quote_count}  \n"
        f"**Highest ID:** {quote_max}  \n"
        f"**Shortest Quote:** {quote_shortest[0]} ({quote_shortest[1]} chars)  \n"
        f"**Longest Quote:** {quote_longest[0]} ({quote_longest[1]} chars)  \n"
        f"**Highest Legacy Rank:** {quote_highest_rank[0]} ({quote_highest_rank[1]})  \n"
        f"**Most Reactions:** {quote_max_reactions[0]} ({quote_max_reactions[1]})  \n  \n"
        f"**Most Participated** "
    )

    if not full_output:
        stats_message += f"(Top 5 of {len(quote_nicks)} in `quote_stats full`):  \n"
    else:
        stats_message += f"(Expand message for full stats):  \n"

    nick_count: int = 0
    stats_details: str = ""
    for nick in sorted(quote_nicks, key=lambda n: len(quote_nicks[n]), reverse=True):
        if len(quote_nicks[nick]) < 10:
            stats_details += f"{nick.replace('`','-')}: {len(quote_nicks[nick])} ({quote_nicks[nick]})  \n"
        else:
            stats_details += f"{nick}: {len(quote_nicks[nick])}  \n"
        nick_count += 1
        if not full_output and nick_count >= 5:
            break

    if full_output:
        # split stats to build expandable message
        message: str = "".join(stats_details.splitlines(keepends=True)[0:5])
        expanded_message: str = "".join(stats_details.splitlines(keepends=True)[5:])
        await plugin.respond_notice(command, stats_message + message, expanded_message=expanded_message)
    else:
        await plugin.respond_notice(command, stats_message + stats_details)


async def quote_add_reaction(client: AsyncClient, room_id: str, event: UnknownEvent):
    """
    Adds reactions to quotes if their event id is known (and tracked in tracked_messages)
    :param client: AsyncClient:
    :param room_id: str:
    :param event: UnknownEvent
    :return:
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        quotes = {}

    tracked_quotes: list[TrackedQuote]
    tracked_quotes = await plugin.read_data("tracked_quotes")
    if not tracked_quotes:
        tracked_quotes = []

    relates_to: str = event.source["content"]["m.relates_to"]["event_id"]
    reaction: str = event.source["content"]["m.relates_to"]["key"]
    quote_id: str = "-1"

    for tracked_quote in tracked_quotes:
        if relates_to == tracked_quote.event_id:
            quote_id = str(tracked_quote.quote_id)
            break

    if quote_id != "-1":
        quote_object: Quote = await find_quote_by_id(quotes, quote_id)
        # strip " <int>" from reactions to avoid tracking clicks on self-posted reactions
        reaction = re.sub(r"\s\d+", "", reaction)
        await quote_object.quote_add_reaction(reaction)
        quotes[quote_id] = quote_object
        await plugin.store_data("quotes", quotes)


async def upgrade_quotes(command):
    """
    Upgrade all quotes to the most recent version
    :return:
    """

    quotes: dict[str, Quote] = await plugin.read_data("quotes")
    if not quotes:
        quotes = {}

    upgraded_quotes: int = 0
    upgrade_successful: bool = True
    for quote in quotes.values():
        if quote.get_version() < current_version:
            if not quote.upgrade():
                upgrade_successful = False
            else:
                upgraded_quotes += 1

    if upgrade_successful:
        await plugin.store_data("quotes", quotes)
        await plugin.store_data("store_version", current_version)
        await plugin.respond_notice(
            command,
            f"Success: upgraded {upgraded_quotes} of {len(quotes)} Quotes to Version {current_version}",
        )
    else:
        await plugin.respond_notice(
            command,
            f"Error: upgraded {upgraded_quotes} of {len(quotes)} Quotes to Version {current_version}",
        )


async def quote_replace_nick_command(command):
    """
    Replace a given nickname with another given nickname in ALL QUOTES!
    This creates a backup of the plugin's data before replacing the nicks.

    :param command:
    :return:
    """

    if len(command.args) == 2 or (len(command.args) == 3 and command.args[0] == "-s"):
        quotes: dict[str, Quote] = await plugin.read_data("quotes")
        if not quotes:
            await plugin.respond_notice(command, f"Error: no quotes stored")
        else:
            # create a backup file, don't replace anything unless it is successful
            if not await plugin.backup_data():
                await plugin.respond_notice(command, f"Error creating backup file, nicks not replaced.")
                return

            num_quotes: int = 0
            num_nicks: int = 0
            quote_ids: list[str] = []

            if command.args[0] == "-s":
                no_comment: bool = True
                orig_nick: str = command.args[1]
                new_nick: str = command.args[2]
            else:
                no_comment: bool = False
                orig_nick: str = command.args[0]
                new_nick: str = command.args[1]

            quote: Quote
            quote_line: QuoteLine
            for quote in quotes.values():
                old_num_nicks: int = num_nicks
                replaced_nicks: list[str] = []
                for quote_line in quote.lines:
                    if quote_line.nick == orig_nick:
                        num_nicks += 1
                        if new_nick not in replaced_nicks:
                            if not no_comment:
                                quote.lines = [
                                    QuoteLine(
                                        f"{new_nick} as {repr(orig_nick)}",
                                        nick=None,
                                        message_type="annotation",
                                    )
                                ] + quote.lines
                            replaced_nicks.append(new_nick)
                        quote_line.nick = new_nick

                # increase number of changed quotes if number of replaced nicks has changed
                if num_nicks > old_num_nicks:
                    quote_ids.append(str(quote.id))
                    num_quotes += 1

            if num_quotes > 0:
                await plugin.store_data("quotes", quotes)
            await plugin.respond_notice(
                command,
                f"**{num_nicks}** occurrences of **{repr(orig_nick)}** replaced by **{new_nick}** in **{num_quotes}** " f"quotes.",
                expanded_message=f"Affected quotes: {', '.join(quote_ids)}",
            )

    else:
        await plugin.respond_notice(
            command,
            f"Usage: `quote_replace_nick [-s] <old_nick> <new_nick>`  \n`-s` switch skips adding an annotation",
        )


setup()
