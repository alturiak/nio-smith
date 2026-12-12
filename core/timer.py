"""
A timer of the old plugin interface (core/compat/plugin.py), kept in the plugins' state by jsonpickle. core/scheduler.py runs them,
see core/compat/legacy.py
"""

import datetime
from collections.abc import Callable


class Timer:
    def __init__(
        self,
        name: str,
        method: Callable,
        frequency: str | datetime.timedelta | None = None,
        last_execution: datetime.datetime | None = None,
        timer_type: str = "static",
    ):
        """
        A class for storing timers that call a specific method in a specified interval
        :param name: the name of a timer, usually derived from the plugin that added it and the name of the method that is being called
        :param method: the method called when the timer is triggered
        :param frequency: the frequency in which the timer is allowed to trigger, None will allow the timer to trigger every time it is being called
        :param last_execution: timestamp of the timer's last execution
        :param timer_type: type of the timer, either static (default) or dynamic
        """

        self.name: str = name
        self.method: Callable = method
        self.last_execution: datetime.datetime | None = last_execution
        self.timer_type: str = timer_type
        self.valid_frequencies: list[str] = ["weekly", "daily", "hourly"]
        """List of valid hardcoded frequencies needed for special cases"""

        if frequency is None or isinstance(frequency, datetime.timedelta) or (isinstance(frequency, str) and frequency in self.valid_frequencies):
            self.frequency: str | datetime.timedelta | None = frequency
        else:
            raise Exception
