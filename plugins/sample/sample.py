"""
A collection of sample commands showing the plugin interface smith_api (docs/PLUGINS.md), also a template for plugins. The
release tests use it to check the parts of the interface the other plugins don't use yet.
"""

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from random import randrange
from typing import Any

from PIL import Image

from smith_api import (
    ButtonContext,
    CommandContext,
    Context,
    Edit,
    EventContext,
    MatrixRequestError,
    Message,
    Plugin,
    Reaction,
    Room,
    TimerContext,
    UpgradeContext,
    User,
    UserError,
)


@dataclass
class Config:
    """sample.yaml"""

    # read by sample_read_config
    default_message: str = "this is the default message"


# data_version 2: the stored message is kept as text under "message", version 1 (the old interface) kept an object
plugin = Plugin("sample", category="General", description="Just a simple sample.", config=Config, data_version=2)


@plugin.migration(from_version=1)
def message_as_text(data: dict[str, Any]) -> dict[str, Any]:
    """Data of the old interface kept the message as an object under "sample", read by jsonpickle"""

    sample: Any = data.pop("sample", None)
    message: Any = getattr(sample, "message", None) or (sample.get("message") if isinstance(sample, dict) else None)
    if message:
        data["message"] = message
    data.pop("tracked_message", None)
    return data


@plugin.on_start
async def started(ctx: Context):
    ctx.log.info(f"Sample plugin started, {len(ctx.bot.rooms())} rooms")


@plugin.daily(at="04:00")
async def daily(ctx: TimerContext):
    """A timer running every day at 04:00 in the bot's time zone"""
    ctx.log.info("This runs every day at 04:00")


@plugin.on_room_upgrade
async def room_upgraded(ctx: UpgradeContext, old_room_id: str, new_room_id: str):
    """What the plugin keeps about rooms would move to the replacement room here; watches and buttons move by themselves"""
    ctx.log.info(f"{old_room_id} has been replaced by {new_room_id}")


@plugin.command()
async def sample(ctx: CommandContext):
    """A simple sample command, producing a simple sample output"""
    await ctx.reply("This is a sample output", notice=False)


@plugin.command(power_level=50)
async def sample_store(ctx: CommandContext, *message: str):
    """Store a message persistently"""

    if not message:
        raise UserError("No message supplied")
    await ctx.data.set("message", " ".join(message))
    await ctx.reply(f'Message "{" ".join(message)}" stored successfully')


@plugin.command()
async def sample_read(ctx: CommandContext):
    """Read the stored message"""

    message: str | None = await ctx.data.get("message")
    if message is None:
        raise UserError("Message could not be loaded")
    await ctx.reply(f"Message: {message}", notice=False, delay=200)


@plugin.command()
async def sample_clear(ctx: CommandContext):
    """Clear the stored message"""

    if not await ctx.data.delete("message"):
        raise UserError("Could not clear message as no message was stored")
    await ctx.reply("Message cleared")


@plugin.command()
async def sample_link_user(ctx: CommandContext, user: User):
    """Given a user id or display name, produce a link to the user"""

    # linked users are mentioned, which notifies them. Pass mentions=False to only link them, e.g. for quotes
    await ctx.reply(f"Requested user: {user.id}, User Link: {await user.link()}", notice=False)


@plugin.command()
async def sample_user(ctx: CommandContext):
    """Respond with the user id, display name and power level of the user issuing the command"""

    name: str = await ctx.sender.display_name()
    level: int = await ctx.room.power_level(ctx.sender.id)
    await ctx.reply(f"Command received from {name} ({ctx.sender.id}) with power level {level}. Userlink: {await ctx.sender.link()}", notice=False)


@plugin.command()
async def sample_profile(ctx: CommandContext, user: User):
    """Show a user's global display name"""

    try:
        profile = await ctx.users.profile(user.id)
    except MatrixRequestError as err:
        if err.status == 404:
            raise UserError(f"{user.id} has no profile")
        raise
    await ctx.reply(f"Profile of {user.id}: {profile.display_name or 'no display name'}")


@plugin.command()
async def sample_room(ctx: CommandContext, room: Room | None = None):
    """Describe a room the bot is in, this one if none is given"""

    room = room or ctx.room
    if not ctx.bot.is_in_room(room.id):
        raise UserError(f"I'm not in {room.id}")
    encrypted: str = "encrypted" if room.encrypted else "not encrypted"
    await ctx.reply(f"Room {room.name}: version {room.version}, {encrypted}, {room.member_count} members, direct chat: {'yes' if room.is_direct else 'no'}")


@plugin.command()
async def sample_bot(ctx: CommandContext):
    """Show what the bot tells plugins about itself"""

    plugins: int = len(ctx.bot.plugins())
    await ctx.reply(f"I'm {ctx.bot.user_id} on {ctx.bot.server_name}, version {ctx.bot.version}, in {len(ctx.bot.rooms())} rooms, with {plugins} plugins")


@plugin.command()
async def sample_reaction_test(ctx: CommandContext):
    """Post a message and post the first reaction to it"""

    sent = await ctx.reply("A reaction to this message will be tracked and posted back to the room.", notice=False)
    await ctx.reply(f"Tracking Event ID {sent.id}")
    # a watch of the reactions to the message, kept across restarts until it's ended
    ctx.watch(Reaction, of=sent, handler=reaction_received)


@plugin.handler
async def reaction_received(ctx: EventContext[Reaction]):
    await ctx.reply(f"Reaction received to event {ctx.event.relates_to} received: {ctx.event.key}. Disabling reaction tracking.")
    ctx.unwatch(Reaction, handler=reaction_received, of=ctx.event.relates_to)


@plugin.command()
async def sample_react(ctx: CommandContext):
    """Post reactions to a command"""

    message = ctx.room.message(ctx.event.id)
    await message.react("Hello")
    await message.react("👋")


@plugin.command()
async def sample_buttons(ctx: CommandContext):
    """Post a message offering two buttons: 🅰️ posts who clicked it, 🅱️ removes both buttons"""

    sent = await ctx.reply("Click 🅰️ to say hello, 🅱️ to remove the buttons")
    await sent.add_buttons({"🅰️": button_hello, "🅱️": button_remove})


@plugin.handler
async def button_hello(ctx: ButtonContext):
    await ctx.reply(f"Button {ctx.key} clicked by {ctx.sender.id}")


@plugin.handler
async def button_remove(ctx: ButtonContext):
    await ctx.message.remove_buttons()
    await ctx.reply("Buttons removed")


@plugin.command()
async def sample_watch_edits(ctx: CommandContext, seconds: int = 60):
    """Watch edits of the command for [seconds], showing each in the answer"""

    sent = await ctx.reply(f"Watching edits of your message for {seconds} seconds")
    # the watch keeps what its handler needs to know about the message: the answer to edit, and the number of edits so far
    ctx.watch(Edit, of=ctx.event, handler=edited, expires=timedelta(seconds=seconds), context={"answer": sent.id, "edits": 0})


@plugin.handler
async def edited(ctx: EventContext[Edit]):
    edits: int = ctx.context["edits"] + 1
    await ctx.room.message(ctx.context["answer"]).edit(f"Edit {edits}: {ctx.event.body}")
    ctx.set_context({**ctx.context, "edits": edits})


async def describe(word: str) -> str | None:
    """The notice for a word, none for words starting with an underscore"""
    return None if word.startswith("_") else f"Notice for {word}"


@plugin.command()
async def sample_notices(ctx: CommandContext, *words: str):
    """Post a notice per word, kept in step with edits of the command for ten minutes"""

    notices = ctx.notices(describe)
    await notices.update(list(words))
    ctx.watch(Edit, of=ctx.event, handler=notices_edited, expires=timedelta(minutes=10), context=notices.posted)


@plugin.handler
async def notices_edited(ctx: EventContext[Edit]):
    notices = ctx.notices(describe, posted=ctx.context)
    # the words after the command
    ctx.set_context(await notices.update(ctx.event.body.split()[1:]))


@plugin.command()
async def sample_replace(ctx: CommandContext):
    """Post a message and edit it afterwards"""

    sent = await ctx.reply('<font color="red">This was a triumph.</font>', notice=False)
    await asyncio.sleep(3)
    await sent.edit('<font color="green">This was a triumph. I\'m making a note here: huge success.</font>')


@plugin.command()
async def sample_add_command(ctx: CommandContext):
    """Add a command `sample_remove_command` and a watch of reactions in this room, which remove both again"""

    ctx.commands.add("sample_remove_command", remove_command, help="Remove the command `sample_remove_command` again")
    ctx.watch(Reaction, handler=reaction_removes_command)
    await ctx.reply(
        "Dynamic command `sample_remove_command` and dynamic hook for reactions activated.  \nUse `sample_remove_command` or a reaction to disable again",
        notice=False,
    )


async def remove_dynamic(ctx: CommandContext | EventContext) -> None:
    ctx.commands.remove("sample_remove_command")
    ctx.unwatch(Reaction, handler=reaction_removes_command)
    await ctx.reply("Dynamic command `sample_remove_command` and hook for reactions deactivated.", notice=False)


@plugin.handler
async def remove_command(ctx: CommandContext):
    await remove_dynamic(ctx)


@plugin.handler
async def reaction_removes_command(ctx: EventContext[Reaction]):
    await remove_dynamic(ctx)


@plugin.command()
async def sample_schedule(ctx: CommandContext, seconds: int):
    """Post a message after [seconds], also if the bot is restarted meanwhile"""

    if not 0 < seconds <= 3600:
        raise UserError("Give between 1 and 3600 seconds.")
    ctx.schedule.after(timedelta(seconds=seconds), scheduled, key=ctx.event.id, context={"room": ctx.room.id, "user": ctx.sender.id, "seconds": seconds})
    await ctx.reply(f"I'll be back in {seconds} seconds")


@plugin.handler
async def scheduled(ctx: TimerContext):
    await ctx.send(ctx.context["room"], f"I'm back, {ctx.context['user']}, after {ctx.context['seconds']} seconds")


@plugin.command()
async def sample_sleep(ctx: CommandContext):
    """Sleep for five seconds, then post a message, to test that other plugins aren't blocked meanwhile"""

    # commands of other plugins keep running meanwhile, calls of this plugin's handlers wait for it (see `concurrent`)
    random_int: int = randrange(1000)
    await ctx.reply(f"ID: {random_int} - before timer", notice=False)
    await asyncio.sleep(5)
    await ctx.reply(f"ID: {random_int} - after timer", notice=False)


@plugin.command()
async def sample_expandable_message(ctx: CommandContext):
    """Send a message that can be expanded to view its full content"""
    await ctx.reply("This part is always visible", notice=False, expanded="This part is only visible when the message is expanded.")


@plugin.command()
async def sample_expandable_notice(ctx: CommandContext):
    """Send a notice that can be expanded to view its full content"""
    await ctx.reply("This part is always visible", expanded="This part is only visible when the message is expanded.")


@plugin.command()
async def sample_send_image(ctx: CommandContext):
    """Generate a small image and post it"""
    await ctx.send_image(ctx.room.id, Image.new("RGBA", (40, 40), (255, 0, 0, 255)), caption="A red square")


@plugin.command()
async def sample_fetch_image(ctx: CommandContext, url: str = "https://avatars.githubusercontent.com/u/1785173?s=120&v=4"):
    """Fetch an image and post it"""

    image = await ctx.fetch_image(url)
    if image is None:
        raise UserError("Error fetching image")
    await ctx.send_image(ctx.room.id, image)


@plugin.command()
async def sample_list_servers_on_room(ctx: CommandContext):
    """List the homeservers of the members of this room"""
    await ctx.reply(f"Homeservers in this room: {', '.join(ctx.federation.servers([ctx.room.id]))}")


@plugin.command()
async def sample_count_rooms_for_server(ctx: CommandContext, server: str):
    """Post a count of rooms shared with users on a given server"""
    await ctx.reply(f"I'm sharing {len(ctx.federation.rooms_on(server))} rooms with users on {server}")


@plugin.command()
async def sample_link_users_per_server(ctx: CommandContext):
    """List all users in the room by their homeserver"""

    servers: list[str] = ctx.federation.servers([ctx.room.id])
    lines: list[str] = []
    for server, user_ids in ctx.federation.users_on(servers, [ctx.room.id]).items():
        links: list[str] = []
        for user_id in user_ids:
            member = await ctx.room.member(user_id)
            links.append(member.link() if member else user_id)
        lines.append(f"Server: {server}  \n  {', '.join(links)}")
    # only list the users, without notifying them
    await ctx.reply("  \n".join(lines), mentions=False)


@plugin.command()
async def sample_test_message_delay(ctx: CommandContext):
    """Send notices in quick succession, to test the reaction to being rate-limited"""

    for number in range(20):
        await ctx.reply(f"Message #{number + 1}: {datetime.now()}{' (rate-limited)' if ctx.bot.rate_limited else ''}")


@plugin.command()
async def sample_read_config(ctx: CommandContext):
    """Read the value `default_message` from the plugin's configuration"""
    await ctx.reply(f"Configuration value: {ctx.config.default_message}", notice=False)


@plugin.command()
async def sample_markdown(ctx: CommandContext):
    """Post a message containing a markdown code block"""
    await ctx.reply("This is a test message header\n\n```python\nimport markdown\n```\n\nThis is a test message footer")


@plugin.command()
async def sample_read_reply(ctx: CommandContext):
    """Quote the message the command replies to, read from the room's history"""

    if ctx.event.reply_to is None:
        raise UserError("Reply to a message with this command")
    original: Message | None = await ctx.room.read_message(ctx.event.reply_to)
    if original is None:
        raise UserError("Could not read the message replied to")
    # what this plugin attached to a message of the bot, e.g. with sample_ref
    attached: str = f" · ref: {json.dumps(original.ref)}" if original.ref is not None else ""
    await ctx.reply(f"Replied to: {original.body}{attached}")


@plugin.command()
async def sample_ref(ctx: CommandContext, *words: str):
    """Attach the words to a message, edit it, and read them back by replying sample_read_reply to it"""

    if not words:
        raise UserError("Usage: `sample_ref <words>`")
    # what a message shows, for commands replying to it or reactions to it, kept in the message instead of the plugin's data
    sent = await ctx.reply(f"Words attached to this message: {' '.join(words)}", ref={"words": list(words)})
    # edits keep it
    await sent.edit(f"Words attached to this message, edited: {' '.join(words)}")
