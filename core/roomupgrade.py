"""
Follow room upgrades: join the replacement of an upgraded room, move everything that's tied to the old room to the new one
and tell the room what has to be changed manually.

Settings are only moved if the upgrade is legitimate and doesn't allow anyone to use commands they couldn't use before:
- the new room names the old one as its predecessor and has been created by the user who closed the old room,
- if botmasters are configured (`matrix.botmasters`), one of them has closed the old room or invited the bot to the new one,
- for commands restricted to the old room which require a power level: the upgrading user had that power level, and nobody
  gains it through the upgrade.
"""

import asyncio
import json
import logging
import os
from collections.abc import Iterable
from time import time

from core import roommap
from core.backend import Backend, RoomInfo
from core.files import preserve_damaged_file, write_file_atomically
from core.messages import send_text
from core.powerlevels import CREATOR_POWER_LEVEL, has_privileged_creators
from smith_api.errors import MatrixRequestError

logger = logging.getLogger(__name__)

RETRY_SECONDS = 300  # time between attempts if joining or verifying a room fails
REQUEST_TIMEOUT = 60
# unauthorised invites are rejected after this time, unless it turns out they're invites to the replacement of a room
INVITE_GRACE_SECONDS = 60

# states of an upgrade
WAITING = "waiting"  # not joined or verified yet
APPLYING = "applying"  # verified, settings are being moved
DONE = "done"
REFUSED = "refused"  # settings are not moved without a manual room_migrate


class RoomState:
    """The parts of a room's state needed to verify an upgrade, taken from the raw state events"""

    def __init__(self, events: list[dict]):
        self.events: dict[str, dict] = {event.get("type"): event for event in events if event.get("state_key") == ""}
        self.create: dict = self.events.get("m.room.create", {})
        self.creators: set[str] = set()
        content: dict = self.create.get("content", {})
        if has_privileged_creators(str(content.get("room_version", "1"))):
            self.creators = {self.create.get("sender"), *content.get("additional_creators", [])}
        self.power_levels: dict | None = self.events.get("m.room.power_levels", {}).get("content")

    def content(self, event_type: str) -> dict:
        return self.events.get(event_type, {}).get("content", {})

    @property
    def default_level(self) -> int:
        return int((self.power_levels or {}).get("users_default", 0))

    @property
    def listed_users(self) -> set[str]:
        """all users who may have a level differing from the default"""

        users: set[str] = set((self.power_levels or {}).get("users", {})) | self.creators
        if self.power_levels is None:
            users.add(self.create.get("sender"))
        return users

    def level(self, user_id: str) -> int:
        if user_id in self.creators:
            return CREATOR_POWER_LEVEL
        if self.power_levels is None:
            return 100 if user_id == self.create.get("sender") else 0
        return int(self.power_levels.get("users", {}).get(user_id, self.default_level))


class RoomUpgrader:
    def __init__(self, backend: Backend, store_dir: str, follow: bool = True, leave_old_room: bool = True, botmasters: Iterable[str] = ()):
        """
        Loads the known upgrades, so this has to be instantiated before the plugins are loaded.

        Args:
            backend (Backend): the bot's Matrix client

            store_dir (str): directory the known upgrades are saved to

            follow (bool): whether to follow upgrades automatically

            leave_old_room (bool): whether to leave the old room after a successful upgrade

            botmasters (Iterable[str]): the users allowed to invite the bot, everybody if empty: the bot only joins the
                replacement of a room by itself if one of them has upgraded the room
        """
        self.backend: Backend = backend
        self.follow: bool = follow
        self.leave_old_room: bool = leave_old_room
        self.botmasters: set[str] = set(botmasters)
        self.path: str = os.path.join(store_dir, "room_upgrades.json")
        self.plugin_loader = None

        # upgrades by old room id
        self.upgrades: dict[str, dict] = {}
        self.__next_attempt: dict[str, float] = {}
        self.__deferred_invites: dict[str, float] = {}
        # replacement rooms the bot has been invited to, by a botmaster or by others
        self.__invited: set[str] = set()
        self.__unauthorised_invites: set[str] = set()
        self.__running: set[str] = set()
        # upgrades to process again right after the running attempt, see invited()
        self.__restart: set[str] = set()
        self.__tasks: set[asyncio.Task] = set()
        self.__lock: asyncio.Lock = asyncio.Lock()
        self.__load()

    def __load(self):
        roommap.clear()
        if not os.path.isfile(self.path):
            return

        try:
            with open(self.path, encoding="utf-8") as file:
                self.upgrades = json.load(file)
            # the order of the entries is the order the upgrades have been applied in
            for old_room_id, upgrade in self.upgrades.items():
                if upgrade["status"] in [APPLYING, DONE]:
                    roommap.add(old_room_id, upgrade["new"])
        except Exception as err:
            logger.critical(f"Could not load room upgrades from {self.path}: {err}")
            preserve_damaged_file(self.path)
            self.upgrades = {}

    def __save(self):
        try:
            write_file_atomically(self.path, json.dumps(self.upgrades, indent=2))
        except OSError as err:
            logger.critical(f"Could not save room upgrades to {self.path}: {err}")

    def is_replacement(self, room_id: str) -> bool:
        """
        :param room_id: a room
        :return: True, if the room is the replacement of a room and is going to be joined by the upgrader. False for finished
                 and refused upgrades, invites to those rooms are handled like any other invite.
        """

        for upgrade in self.upgrades.values():
            if upgrade["new"] == room_id and upgrade["status"] == WAITING and (self.follow or upgrade.get("manual")):
                return True
        # upgrades which haven't been recorded yet
        return self.follow and any(room.replacement_room == room_id and room.room_id not in self.upgrades for room in self.__rooms())

    def __rooms(self) -> list[RoomInfo]:
        """The rooms the bot has joined"""
        return [room for room_id in self.backend.rooms() if (room := self.backend.room(room_id))]

    def invited(self, room_id: str, authorised: bool):
        """
        Called if the bot has been invited to the replacement of a room: try to join without further delay
        :param room_id: the replacement room
        :param authorised: whether the inviter is allowed to invite the bot. If not, the bot only joins if the room has been
                           upgraded by a botmaster, and rejects the invite otherwise.
        :return:
        """

        (self.__invited if authorised else self.__unauthorised_invites).add(room_id)
        # upgrades which haven't been recorded yet are started by on_sync() at the end of this sync
        for room in self.__rooms():
            if room.replacement_room == room_id:
                self.__next_attempt.pop(room.room_id, None)
        for old_room_id, upgrade in list(self.upgrades.items()):
            if upgrade["new"] == room_id:
                self.__next_attempt.pop(old_room_id, None)
                if old_room_id in self.__running:
                    # the running attempt may have failed to join before the invite arrived
                    self.__restart.add(old_room_id)
                else:
                    self.__start(old_room_id)

    def defer_rejection(self, room_id: str):
        """
        Reject an unauthorised invite later, as the room may turn out to be the replacement of a room
        :param room_id: the room the bot has been invited to
        :return:
        """

        self.__deferred_invites.setdefault(room_id, time())

    def cancel_rejection(self, room_id: str):
        self.__deferred_invites.pop(room_id, None)

    async def request(self, old_room_id: str, new_room_id: str):
        """
        Manually move everything from one room to another, without verifying that it is its replacement
        :param old_room_id: the replaced room
        :param new_room_id: its replacement
        :return:
        """

        self.upgrades.pop(old_room_id, None)
        self.upgrades[old_room_id] = {"new": new_room_id, "status": WAITING, "manual": True}
        self.__save()
        self.__next_attempt.pop(old_room_id, None)
        self.__start(old_room_id)

    async def on_sync(self):
        """
        Called after each sync: look for upgraded rooms and continue unfinished upgrades. The tasks run in the background, as
        their requests must not delay the processing of the sync responses they depend on.
        :param response:
        :return:
        """

        if self.follow:
            for room in self.__rooms():
                new_room_id: str | None = room.replacement_room
                if not new_room_id or new_room_id == room.room_id:
                    continue
                upgrade: dict | None = self.upgrades.get(room.room_id)
                # a refused upgrade, or one nobody has invited the bot for, is only considered again if the room points to another replacement
                replaceable: bool = upgrade is not None and (upgrade["status"] == REFUSED or upgrade.get("needs_invite", False))
                if upgrade is None or (replaceable and upgrade["new"] != new_room_id):
                    self.upgrades.pop(room.room_id, None)
                    self.upgrades[room.room_id] = {"new": new_room_id, "status": WAITING}
                    self.__save()
                    logger.info(f"Room {room.room_id} has been upgraded to {new_room_id}")

        for old_room_id, upgrade in list(self.upgrades.items()):
            unfinished: bool = upgrade["status"] in [WAITING, APPLYING] or upgrade.get("notice")
            if unfinished and (self.follow or upgrade.get("manual")):
                self.__start(old_room_id)

        await self.__handle_deferred_invites()

    async def __handle_deferred_invites(self):
        for room_id, since in list(self.__deferred_invites.items()):
            if self.is_replacement(room_id):
                del self.__deferred_invites[room_id]
                self.invited(room_id, authorised=False)
            elif time() - since >= INVITE_GRACE_SECONDS:
                del self.__deferred_invites[room_id]
                if room_id not in self.backend.rooms():
                    logger.warning(f"Rejecting invite to {room_id} due to unauthorised invite.")
                    self.__run_in_background(self.backend.leave(room_id))

    def __run_in_background(self, coroutine):
        task: asyncio.Task = asyncio.create_task(coroutine)
        self.__tasks.add(task)
        task.add_done_callback(self.__tasks.discard)

    def __start(self, old_room_id: str):
        if old_room_id not in self.__running and time() >= self.__next_attempt.get(old_room_id, 0):
            self.__running.add(old_room_id)
            self.__run_in_background(self.__process(old_room_id))

    async def __process(self, old_room_id: str):
        try:
            # one upgrade at a time, as they may depend on each other
            async with self.__lock:
                upgrade: dict = self.upgrades[old_room_id]
                if upgrade["status"] in [WAITING, APPLYING]:
                    await self.__continue_upgrade(old_room_id, upgrade)
                if upgrade.get("notice"):
                    await self.__send_notice(old_room_id, upgrade)
        except Exception:
            logger.exception(f"Error while upgrading room {old_room_id}")
            self.__next_attempt[old_room_id] = time() + RETRY_SECONDS
        finally:
            self.__running.discard(old_room_id)
            if old_room_id in self.__restart:
                self.__restart.discard(old_room_id)
                self.__next_attempt.pop(old_room_id, None)
                self.__start(old_room_id)

    async def __continue_upgrade(self, old_room_id: str, upgrade: dict):
        new_room_id: str = upgrade["new"]
        manual: bool = upgrade.get("manual", False)

        if upgrade["status"] == WAITING:
            if roommap.resolve(new_room_id) == old_room_id and not manual:
                await self.__refuse(old_room_id, upgrade, "the new room has been replaced by the old one before")
                return

            if new_room_id not in self.backend.rooms():
                if not manual and not await self.__may_join(old_room_id, upgrade):
                    return
                if await self.__join(old_room_id, new_room_id):
                    # continue as soon as the room is part of a sync response
                    upgrade["joined"] = True
                    self.__save()
                else:
                    self.__next_attempt[old_room_id] = time() + RETRY_SECONDS
                    if not upgrade.get("announced"):
                        upgrade["announced"] = True
                        self.__save()
                        await self.__post(old_room_id, f"I couldn't join the new room `{new_room_id}`. Please invite me to it.")
                return

            if not manual:
                verified: tuple[bool, str] | None = await self.__verify(old_room_id, new_room_id)
                if verified is None:
                    self.__next_attempt[old_room_id] = time() + RETRY_SECONDS
                    return
                legitimate, reason = verified
                if reason:
                    await self.__refuse(old_room_id, upgrade, reason, leave=not legitimate and upgrade.get("joined", False))
                    return

            upgrade["status"] = APPLYING
            # keep the entries in the order the upgrades have been applied in
            self.upgrades[old_room_id] = self.upgrades.pop(old_room_id)
            roommap.add(old_room_id, new_room_id)
            self.__save()

        target: str = roommap.resolve(new_room_id)
        notes: list[str] = await self.plugin_loader.migrate_room(old_room_id, target)
        upgrade["notice"] = await self.__compose_notice(old_room_id, target, notes)
        upgrade["status"] = DONE
        self.__save()
        logger.info(f"Moved settings of room {old_room_id} to {target}")

    async def __may_join(self, old_room_id: str, upgrade: dict) -> bool:
        """
        Whether the bot may join the replacement of a room: anyone sharing a room with it can close that room and point to any
        other, which mustn't get the bot into rooms only botmasters may invite it to
        """

        new_room_id: str = upgrade["new"]
        if not self.botmasters or new_room_id in self.__invited:
            return True
        if not upgrade.get("needs_invite"):
            state: RoomState | None = await self.__get_state(old_room_id)
            if state is None:
                self.__next_attempt[old_room_id] = time() + RETRY_SECONDS
                return False
            tombstone: dict = state.events.get("m.room.tombstone", {})
            upgrader: str = tombstone.get("sender", "")
            if upgrader in self.botmasters and tombstone.get("content", {}).get("replacement_room") == new_room_id:
                return True
            logger.warning(f"Not joining {new_room_id}, the replacement of {old_room_id}, without an invite by a botmaster: {upgrader} isn't one")
            # kept, so that the room is only told once
            upgrade["needs_invite"] = True
            self.__save()
            await self.__post(
                old_room_id,
                f"This room has been replaced by `{new_room_id}`. I only follow if one of my botmasters invites me there, as the room wasn't upgraded by one.",
            )
        if new_room_id in self.__unauthorised_invites:
            # a botmaster can't invite the bot as long as there's another invite
            self.__unauthorised_invites.discard(new_room_id)
            logger.warning(f"Rejecting invite to {new_room_id} due to unauthorised invite.")
            await self.backend.leave(new_room_id)
        return False

    async def __refuse(self, old_room_id: str, upgrade: dict, reason: str, leave: bool = False):
        """
        :param old_room_id: the upgraded room
        :param upgrade: the upgrade
        :param reason: why the settings aren't moved
        :param leave: leave the new room again, as it doesn't seem to be a replacement
        :return:
        """

        new_room_id: str = upgrade["new"]
        logger.warning(f"Not moving settings from {old_room_id} to {new_room_id}: {reason}")
        upgrade["status"] = REFUSED
        message: str = (
            f"I did **not** move my settings from `{old_room_id}` to `{new_room_id}`, because {reason}.  \n"
            f"If this is intended, a bot administrator can use `room_migrate {old_room_id} {new_room_id}`."
        )
        if leave:
            self.__save()
            await self.backend.leave(new_room_id)
            await self.__post(old_room_id, message)
        else:
            upgrade["notice"] = message
            self.__save()

    async def __join(self, old_room_id: str, new_room_id: str) -> bool:
        try:
            try:
                await asyncio.wait_for(self.backend.join(new_room_id), REQUEST_TIMEOUT)
                return True
            except MatrixRequestError as err:
                error: MatrixRequestError = err

            # ids of newer rooms don't contain a server name, so our homeserver may need to be told whom to ask
            state: RoomState | None = await self.__get_state(old_room_id)
            sender: str = state.events.get("m.room.tombstone", {}).get("sender", "") if state else ""
            if ":" in sender:
                try:
                    await self.backend.join(new_room_id, via=[sender.split(":", 1)[1]])
                    return True
                except MatrixRequestError as err:
                    error = err
            logger.warning(f"Could not join {new_room_id}, the replacement of {old_room_id}: {error}")
        except Exception as err:
            logger.warning(f"Could not join {new_room_id}, the replacement of {old_room_id}: {err!r}")
        return False

    async def __get_state(self, room_id: str) -> RoomState | None:
        try:
            return RoomState(await asyncio.wait_for(self.backend.room_state(room_id), REQUEST_TIMEOUT))
        except MatrixRequestError as err:
            logger.warning(f"Could not get the state of {room_id}: {err}")
        except Exception as err:
            logger.warning(f"Could not get the state of {room_id}: {err!r}")
        return None

    async def __verify(self, old_room_id: str, new_room_id: str) -> tuple[bool, str] | None:
        """
        Check whether settings may be moved from a room to its replacement
        :param old_room_id: the upgraded room
        :param new_room_id: its replacement
        :return:    None, if it couldn't be checked,
                    otherwise a tuple of: whether the new room is a legitimate replacement, and the reason not to move the
                    settings (empty if they may be moved)
        """

        old: RoomState | None = await self.__get_state(old_room_id)
        new: RoomState | None = await self.__get_state(new_room_id)
        if old is None or new is None or not old.create or not new.create:
            return None

        tombstone: dict = old.events.get("m.room.tombstone", {})
        if tombstone.get("content", {}).get("replacement_room") != new_room_id:
            return False, "the old room doesn't point to the new one"
        if (new.create.get("content", {}).get("predecessor") or {}).get("room_id") != old_room_id:
            return False, "the new room doesn't name the old one as its predecessor"
        upgrader: str = tombstone.get("sender")
        if new.create.get("sender") != upgrader:
            return False, "the new room hasn't been created by the user who closed the old one"

        # levels required by commands restricted to the old room, 0 for those available to all its members
        levels: set[int] = self.plugin_loader.get_restricted_power_levels(old_room_id)
        if levels and new.content("m.room.join_rules").get("join_rule") == "public" != old.content("m.room.join_rules").get("join_rule"):
            return True, "this room is public, unlike the old one, and there are commands restricted to the old room"

        required_levels: set[int] = {level for level in levels if level > 0}
        if not required_levels:
            return True, ""
        if old.level(upgrader) < max(required_levels):
            return True, f"{upgrader} didn't have the power level required for all commands restricted to the old room"

        for required in required_levels:
            if new.default_level >= required > old.default_level:
                return True, f"everybody would get power level {required}, which is required for commands restricted to this room"
            for user_id in sorted(new.listed_users - {self.backend.user_id}):
                if new.level(user_id) >= required > old.level(user_id):
                    return True, f"{user_id} would gain power level {required}, which is required for commands restricted to this room"
        return True, ""

    async def __compose_notice(self, old_room_id: str, new_room_id: str, notes: list[str]) -> str:
        message: str = f"This room replaces `{old_room_id}`. I've moved my settings for it here.\n\n"

        references: list[tuple[str, str]] = self.plugin_loader.find_config_references(new_room_id)
        if references:
            message += f"**Manual changes needed:** replace the old room id with `{new_room_id}` in\n\n"
            message += "".join(f"- {location}: `{room_id}`\n" for location, room_id in references)
            message += "\nUntil then, I'm translating the old id automatically.\n\n"
        else:
            message += "No configuration files need to be changed.\n\n"

        old: RoomInfo | None = self.backend.room(old_room_id)
        new: RoomInfo | None = self.backend.room(new_room_id)
        if old and new:
            if old.encrypted and not new.encrypted:
                notes = notes + ["The old room was encrypted, this one **isn't**."]
            old_level: int = await self.backend.power_level(old_room_id, self.backend.user_id)
            if await self.backend.power_level(new_room_id, self.backend.user_id) < old_level:
                notes = notes + [f"My power level was {old_level} in the old room and is lower here."]
        if notes:
            message += "**Please check:**\n\n" + "".join(f"- {note}\n" for note in notes) + "\n"

        message += "I'm leaving the old room." if self.leave_old_room else "I'm still a member of the old room."
        return message

    async def __send_notice(self, old_room_id: str, upgrade: dict):
        """Post the pending notice of an upgrade to the new room, trying again later if that fails"""

        room_id: str = roommap.resolve(upgrade["new"])
        if await self.__post(room_id, upgrade["notice"]):
            del upgrade["notice"]
            self.__save()
            # only leave once the room has been told about the upgrade
            if upgrade["status"] == DONE and self.leave_old_room and old_room_id in self.backend.rooms():
                await self.backend.leave(old_room_id)
        else:
            self.__next_attempt[old_room_id] = time() + RETRY_SECONDS

    async def __post(self, room_id: str, message: str) -> bool:
        try:
            # make sure the members' devices are known, so that they're able to decrypt the message
            await self.backend.refresh_members(room_id)
            await asyncio.wait_for(send_text(self.backend, room_id, message), REQUEST_TIMEOUT)
            return True
        except MatrixRequestError as err:
            error = str(err)
        except Exception as err:
            error = repr(err)
        # e.g. upgraded rooms usually require a higher power level for posting, so keep the message in the log at least
        logger.warning(f"Could not post to {room_id}: {error}. The message was:\n{message}")
        return False
