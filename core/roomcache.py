import logging
import os
from asyncio import sleep
from importlib.metadata import version

import jsonpickle
import nio
from nio import AsyncClient, Response, SyncResponse

logger = logging.getLogger(__name__)

# 4: rooms replacing a room of version 12 or later were cached with version "1", see core/niofixes.py
SNAPSHOT_VERSION = 4
NIO_VERSION = version("matrix-nio")
SYNC_RETRY_SECONDS = 15


class RoomCache:
    """
    matrix-nio keeps room state (names, members, power levels, ...) in memory only. After a restart the client
    therefore has to ask the homeserver for the complete state of every room again (sync with full_state=True),
    which is what floods the log on each startup.

    RoomCache writes client.rooms to disk together with the sync token it belongs to and restores both on the next
    start, so the bot can continue with a regular incremental sync instead.
    """

    def __init__(self, client: AsyncClient, store_dir: str):
        """
        Args:
            client (nio.AsyncClient): the client whose rooms should be persisted

            store_dir (str): directory the snapshot is written to (usually storage.store_filepath)
        """
        self.client = client
        self.path = os.path.join(store_dir, "room_state.json")
        # True once client.rooms holds all rooms, either restored or received by a full state sync
        self.complete: bool = False

    def restore(self) -> bool:
        """
        Load the saved rooms and sync token into the client. Must be called before the first sync.

        Returns:
            True if the state was restored and a full-state sync is not needed,
            False if there is no usable snapshot (sync_full_state() will then request the complete state).
        """
        try:
            with open(self.path, encoding="utf-8") as f:
                snapshot = jsonpickle.decode(f.read(), keys=False)

            # a snapshot from a different nio version, account or homeserver is not trusted
            if (
                snapshot["version"] != SNAPSHOT_VERSION
                or snapshot["nio"] != NIO_VERSION
                or snapshot["user"] != self.client.user
                or snapshot["homeserver"] != self.client.homeserver
                or not snapshot["next_batch"]
                or not snapshot["rooms"]
            ):
                logger.info("Ignoring room state snapshot, falling back to full state sync")
                return False

            rooms = snapshot["rooms"]
            if not all(isinstance(room, nio.MatrixRoom) for room in rooms.values()):
                raise ValueError("snapshot contains unexpected objects")

            self.client.rooms = rooms
            self.client.next_batch = snapshot["next_batch"]
        except FileNotFoundError:
            logger.info("No room state snapshot found, doing a full state sync")
            return False
        except Exception as e:
            logger.warning(f"Unable to restore room state snapshot ({e!r}), falling back to full state sync")
            return False

        self.complete = True
        logger.info(f"Restored room state for {len(self.client.rooms)} rooms from {self.path}")
        return True

    def track_users(self) -> None:
        """
        Mark the members of all restored encrypted rooms for a device key query. Call after login (the olm machine
        only exists from then on) and before the first sync.

        nio does this itself only for rooms contained in a sync response. An incremental sync leaves out rooms
        without activity, so their members' devices would otherwise not be refreshed after a restart.
        """
        olm = self.client.olm
        if olm is None:
            return

        for room in self.client.rooms.values():
            if room.encrypted:
                olm.update_tracked_users(room)

    async def sync_full_state(self) -> None:
        """
        Request the complete state of all rooms, retrying until it succeeds. Does nothing if the rooms are complete
        already. Call after login and before sync_forever().

        sync_forever(full_state=True) can't be used for this: if its first sync returns an error, it continues without
        full_state, which would leave us with only the rooms that had new activity.
        """
        while not self.complete:
            response = await self.client.sync(timeout=0, full_state=True)
            if isinstance(response, SyncResponse):
                self.complete = True
                # response callbacks are not run by client.sync()
                await self.save(response)
            else:
                logger.warning(f"Full state sync failed ({response}), retrying in {SYNC_RETRY_SECONDS}s...")
                await sleep(SYNC_RETRY_SECONDS)

    async def save(self, response: Response) -> None:
        """
        Response callback, persists the rooms after each sync that changed something. Register with
        client.add_response_callback(room_cache.save, SyncResponse)

        Response callbacks run after nio has processed the sync response, so client.rooms and client.next_batch
        are consistent with each other at this point.
        """
        if not isinstance(response, SyncResponse):
            return

        rooms = response.rooms
        # nio's AsyncClient keeps rooms the bot has left (or has been kicked or banned from), so remove them here
        for room_id in rooms.leave:
            self.client.rooms.pop(room_id, None)

        if not self.complete:
            # never persist a partial set of rooms
            return

        if not (rooms.join or rooms.leave or rooms.invite):
            # nothing changed in any room. Not saving keeps the older token paired with the unchanged state.
            return

        snapshot = {
            "version": SNAPSHOT_VERSION,
            "nio": NIO_VERSION,
            "user": self.client.user,
            "homeserver": self.client.homeserver,
            "next_batch": self.client.next_batch,
            "rooms": self.client.rooms,
        }
        tmp_path: str = f"{self.path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(jsonpickle.encode(snapshot, keys=False))
            os.replace(tmp_path, self.path)
        except Exception as e:
            logger.warning(f"Unable to save room state snapshot: {e!r}")
