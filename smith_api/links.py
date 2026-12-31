"""
Finding the links in a text, e.g. a message. For the bundled plugins, not part of the documented interface yet.
"""

import re
import unicodedata

# longer links are ignored
MAX_LINK_LENGTH: int = 2000
LINK_START: re.Pattern = re.compile(r"(?<![a-z0-9])https?://", re.IGNORECASE)
# characters no link contains, besides blanks: also invisible ones, as copied along from websites
NOT_IN_LINKS: set[str] = {*'<>"`|', *"\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"}
# what ends a link if the other one is right in front of it
ENCLOSED: dict[str, str] = {
    **{"(": ")", "[": "]", "{": "}", "（": "）", "［": "］", "「": "」", "『": "』", "《": "》", "〈": "〉", "【": "】"},
    **{"'": "'", "“": "”", "„": "“”", "‘": "’", "‚": "‘’", "«": "»", "»": "«", "‹": "›", "›": "‹"},
}
# closing brackets and quotation marks belong to a link that contains the opening one, e.g. Foo_(bar)
OPENING: dict[str, str] = {**{closing: opening for opening, closing in ENCLOSED.items() if opening in "([{（［「『《〈【"}, "”": "“", "»": "«"}


def find_links(text: str) -> list[str]:
    """
    :param text: a text, plain or Markdown
    :return: the http and https links it contains, each once, without the punctuation, brackets, quotation marks and
             Markdown around them
    """

    links: list[str] = []
    # where they're first: looking for them again for each one behind a link would take long in long texts
    first: dict[str, int] = {mark: text.find(mark) for mark in "*~"}
    match: re.Match | None = LINK_START.search(text)
    while match:
        end: int = word_end(text, match.start(), match.end())
        if end - match.start() <= MAX_LINK_LENGTH:
            end = trimmed(text, match.start(), match.end(), end, first)
            if end > match.end():
                links.append(text[match.start() : end])
        match = LINK_START.search(text, end)
    return list(dict.fromkeys(links))


def word_end(text: str, start: int, host: int) -> int:
    """
    :param text: a text
    :param start: where a link starts
    :param host: where its host starts
    :return: where the text without blanks containing the link ends: also before a comma followed by another link, and at the
             bracket or quotation mark closing the one in front of the link. More than MAX_LINK_LENGTH behind start if it's
             longer than that.
    """

    before: str = text[start - 1] if start else ""
    closing: str = ENCLOSED.get(before, "")
    depth: int = 0
    for position in range(host, min(len(text), start + MAX_LINK_LENGTH + 1)):
        character: str = text[position]
        if character.isspace() or character in NOT_IN_LINKS or (character in ",;" and LINK_START.match(text, position + 1)):
            return position
        if character in closing:
            depth -= 1
            if depth < 0:
                return position
        elif character == before:
            depth += 1
    return min(len(text), start + MAX_LINK_LENGTH + 1)


def trimmed(text: str, start: int, host: int, end: int, first: dict[str, int]) -> int:
    """
    :param text: a text
    :param start: where a link starts
    :param host: where its host starts
    :param end: where the link ends at the latest
    :return: where it ends without the punctuation and Markdown following it
    """

    # links may end with _, e.g. to videos, so only as many are Markdown as there are right in front of the link
    underscores: int = 0
    while underscores < 3 and underscores < start and text[start - 1 - underscores] == "_":
        underscores += 1

    while end > host:
        last: str = text[end - 1]
        if last == "_" and underscores:
            underscores -= 1
        elif last in "*~":
            # Markdown if there's another one in front of the link
            if not 0 <= first[last] < start:
                break
        elif last in OPENING:
            if text.count(last, start, end) <= text.count(OPENING[last], start, end):
                break
        elif last not in ".,;:!?'\\" and (last.isascii() or not unicodedata.category(last).startswith("P")):
            break
        end -= 1
    return end
