"""
Limits of what a single user can have the bot do, so that they can't keep it busy for everyone else. Botmasters aren't
limited.
"""

import time


class Limiter:
    """Allows a number of actions per user within a period, spread as they like (a token bucket)"""

    def __init__(self, count: int, period: float):
        """
        :param count: actions within the period, 0 for no limit
        :param period: in seconds
        """

        self.count: int = count
        self.period: float = period
        # by user: the actions left at a time (time.monotonic())
        self.__left: dict[str, tuple[float, float]] = {}

    def __current(self, user_id: str, now: float) -> float:
        left, since = self.__left.get(user_id, (float(self.count), now))
        return min(float(self.count), left + (now - since) * self.count / self.period)

    def allow(self, user_id: str) -> bool:
        """Count an action, unless there's none left. :return: whether it may be done"""

        if not self.count:
            return True
        now: float = time.monotonic()
        if len(self.__left) > 1000:
            # those who have all of their actions again don't need an entry
            self.__left = {user: entry for user, entry in self.__left.items() if self.__current(user, now) < self.count}
        left: float = self.__current(user_id, now)
        self.__left[user_id] = (left - 1 if left >= 1 else left, now)
        return left >= 1

    def wait_seconds(self, user_id: str) -> int:
        """:return: how long until the user's next action is allowed, rounded up"""

        missing: float = 1 - self.__current(user_id, time.monotonic())
        return max(1, int(missing * self.period / self.count) + 1) if self.count else 0
