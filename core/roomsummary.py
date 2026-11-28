"""
Room summaries (https://spec.matrix.org/latest/client-server-api/#get_matrixclientv1room_summaryroomidoralias) describe
rooms without having to join them. matrix-nio doesn't support them yet.
"""

import logging
from typing import List, Optional

from nio import AsyncClient
from nio.api import Api

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 30  # seconds
# the endpoint of the specification (v1.15) and the one servers have offered before
ENDPOINTS: List[tuple] = [
    ("/_matrix/client/v1", ["room_summary"]),
    ("/_matrix/client/unstable/im.nheko.summary", ["summary"]),
]


async def get_joined_member_count(client: AsyncClient, room_id: str, via_user_id: str) -> Optional[int]:
    """
    Get the number of members who have joined a room
    :param client: the bot's client
    :param room_id: id of the room
    :param via_user_id: a user in the room, whose server can be asked about it
    :return: the number of joined members, None if the server couldn't tell
    """

    query: dict = {}
    if ":" in via_user_id:
        query["via"] = via_user_id.split(":", 1)[1]

    for base_path, path in ENDPOINTS:
        try:
            response = await client.send(
                "GET",
                Api._build_path(path + [room_id], query, base_path=base_path),
                headers={"Authorization": f"Bearer {client.access_token}"},
                timeout=REQUEST_TIMEOUT,
            )
            async with response:
                if response.status == 200:
                    count = (await response.json()).get("num_joined_members")
                    return count if isinstance(count, int) else None
                logger.info(f"Room summary of {room_id} from {base_path} failed with status {response.status}: {await response.text()}")
        except Exception as err:
            logger.warning(f"Could not get the summary of {room_id}: {err!r}")
            return None
    return None
