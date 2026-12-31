"""
Checks of the songlinks plugin with a stand-in for musiclink.one's API, without a homeserver: the songlink posted for a
link, following an edit of the message, and that neither lets clients show previews of the link.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/songlinks/tests/test_songlinks.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import os
import sys
from types import SimpleNamespace

import yaml

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import LogWatch  # noqa: E402
from smith_api.host import SendOptions  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from songlinks import songlinks  # noqa: E402

ROOM = "!planet-express:example"
FRY = "@fry:example"
SONGS: dict[str, dict[str, str]] = {
    "https://open.spotify.com/track/walking": {"artist": "The Proclaimers", "title": "I'm Gonna Be (500 Miles)", "url": "https://musiclink.one/walking"},
    "https://open.spotify.com/track/sunshine": {"artist": "Katrina", "title": "Walking on Sunshine", "url": "https://musiclink.one/sunshine"},
}

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


def resolve(url: str, params: dict[str, str], **_) -> SimpleNamespace:
    """Answers like musiclink.one's API"""
    return SimpleNamespace(status_code=200, json=lambda: {"data": [SONGS[params["q"]]]})


async def main() -> None:
    songlinks.requests.get = resolve
    with open(os.path.join("plugins", "songlinks", "songlinks.sample.yaml")) as f:
        sample: dict = yaml.safe_load(f)
    config = songlinks.Config(sample["allowed_domains"], sample["patterns"], api_key="good news, everyone")
    bot = FakeBot(songlinks.plugin, config=config, members={ROOM: {FRY: "Fry"}}, power_levels={FRY: 50})

    # the fake bot doesn't keep the options of edits
    edits: list[SendOptions] = []
    edit = bot.host.edit

    async def recorded_edit(room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        edits.append(options)
        await edit(room_id, event_id, text, options)

    bot.host.edit = recorded_edit

    walking, sunshine = SONGS
    await bot.message(walking, room_id=ROOM, sender=FRY)
    check("nothing posted before songlinks are enabled", not bot.sent, bot.texts())

    await bot.command("!songlinks", room_id=ROOM, sender=FRY)
    message = await bot.message(f"Listen to {walking}", room_id=ROOM, sender=FRY)
    posted = bot.sent[-1]
    check("songlink posted", "https://musiclink.one/walking" in posted.text and posted.notice, posted)
    check("songlink without link previews", not posted.options.link_previews, posted.options)

    await bot.edit(message.id, f"Listen to {sunshine}", room_id=ROOM, sender=FRY)
    check("songlink edited along with the message", "https://musiclink.one/sunshine" in posted.current, posted)
    check("edited songlink without link previews", len(edits) == 1 and not edits[0].link_previews, edits)

    for text in [f"I love {walking}.", f"(see {walking})", f"**{walking}**", f"[{walking}]({walking})"]:
        count: int = len(bot.sent)
        await bot.message(text, room_id=ROOM, sender=FRY)
        check(f"one songlink for {text}", len(bot.sent) == count + 1 and "https://musiclink.one/walking" in bot.sent[-1].text, bot.texts()[count:])


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected()
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
