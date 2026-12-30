"""
Runs the timers of plugins: every timer and scheduled call has its next run time, computed from its last run. Intervals add
to it, daily and weekly timers take the next matching time in the bot's time zone (option `timezone`). A timer that was due
while the bot was down runs once after the start, not once for every missed run. The scheduler sleeps until the next run
time, and is woken up when plugins may have changed their timers.
"""

import asyncio
import datetime
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from smith_api.host import later

logger = logging.getLogger(__name__)

# how long the scheduler sleeps at most, also how often it runs its housekeeping (expiring watches and hooks)
MAX_SLEEP: datetime.timedelta = datetime.timedelta(seconds=30)

# how often a job may be started in a row though its next run isn't later than its last
MAX_AGAIN: int = 10

WEEKDAYS: list[str] = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def system_timezone() -> datetime.tzinfo:
    """The time zone of the system, with its daylight saving time rules if they can be found"""

    if tz := os.environ.get("TZ"):
        try:
            return ZoneInfo(tz.removeprefix(":"))
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        with open("/etc/localtime", "rb") as file:
            return ZoneInfo.from_file(file, key="localtime")
    except (OSError, ValueError):
        pass
    # e.g. on Windows: the current offset, without daylight saving time changes
    return datetime.datetime.now().astimezone().tzinfo


def timezone(name: str | None) -> datetime.tzinfo:
    """
    :param name: an IANA time zone, e.g. `Europe/Berlin`, None for the system's
    :raises ValueError: if the time zone is unknown
    """

    if not name:
        return system_timezone()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as err:
        raise ValueError(f"Unknown time zone {name!r}, e.g. Europe/Berlin or UTC") from err


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def time_of_day(value: str | datetime.time) -> datetime.time:
    """
    :param value: `HH:MM` or `HH:MM:SS`, or a time
    :raises ValueError: if it isn't one
    """

    if isinstance(value, datetime.time):
        return value
    try:
        return datetime.time.fromisoformat(value)
    except (TypeError, ValueError) as err:
        raise ValueError(f"{value!r} isn't a time of day like 08:00") from err


def weekday(value: str | int) -> int:
    """
    :param value: the name of a day (`monday`), or its number, 0 for Monday
    :raises ValueError: if it isn't one
    """

    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 6:
        return value
    if isinstance(value, str) and value.lower() in WEEKDAYS:
        return WEEKDAYS.index(value.lower())
    raise ValueError(f"{value!r} isn't a day of the week like monday")


class Schedule:
    """When a timer runs"""

    def next_run(self, last_run: datetime.datetime | None, tz: datetime.tzinfo) -> datetime.datetime:
        """
        :param last_run: when it has run last, None if it never has
        :param tz: the bot's time zone
        :return: when it runs next, possibly in the past: it's due then
        """
        raise NotImplementedError


@dataclass(frozen=True)
class Interval(Schedule):
    """At an interval, first right away"""

    interval: datetime.timedelta

    def next_run(self, last_run: datetime.datetime | None, tz: datetime.tzinfo) -> datetime.datetime:
        return later(last_run, self.interval) if last_run else now()

    def __str__(self) -> str:
        return f"every {self.interval}"


@dataclass(frozen=True)
class Daily(Schedule):
    """
    Once a day, at a time of day, or once a week on a day as well

    :param at: the time of day, in the bot's time zone
    :param on: the day of the week, 0 for Monday, every day if None
    :param right_away: whether it runs right away if it never has, instead of at the next matching time
    """

    at: datetime.time
    on: int | None = None
    right_away: bool = False

    def next_run(self, last_run: datetime.datetime | None, tz: datetime.tzinfo) -> datetime.datetime:
        if last_run is None and self.right_away:
            return now()
        after: datetime.datetime = (last_run or now()).astimezone(tz)
        day: datetime.date = after.date()
        while True:
            if self.on is None or day.weekday() == self.on:
                candidate: datetime.datetime = datetime.datetime.combine(day, self.at, tzinfo=tz)
                if candidate > after:
                    return candidate.astimezone(datetime.UTC)
            day += datetime.timedelta(days=1)

    def __str__(self) -> str:
        return f"{WEEKDAYS[self.on] if self.on is not None else 'daily'} at {self.at.strftime('%H:%M')}"


@dataclass(frozen=True)
class Hourly(Schedule):
    """At the start of every hour, first right away"""

    def next_run(self, last_run: datetime.datetime | None, tz: datetime.tzinfo) -> datetime.datetime:
        if last_run is None:
            return now()
        return last_run.astimezone(tz).replace(minute=0, second=0, microsecond=0).astimezone(datetime.UTC) + datetime.timedelta(hours=1)

    def __str__(self) -> str:
        return "hourly"


@dataclass(frozen=True)
class Once(Schedule):
    """Once, at a given time"""

    at: datetime.datetime

    def next_run(self, last_run: datetime.datetime | None, tz: datetime.tzinfo) -> datetime.datetime:
        return self.at

    def __str__(self) -> str:
        return f"at {self.at.isoformat()}"


@dataclass(eq=False)
class Job:
    """
    A timer that's due at a time, as a plugin offers it to the scheduler

    :param name: unique among the plugin's jobs, for log messages and to keep it from running twice at the same time
    :param due: when it runs next
    :param run: runs it and records the run, under the plugin's lock; it checks whether it still applies
    """

    name: str
    due: datetime.datetime
    run: Callable[[], Awaitable[None]]


class Scheduler:
    """
    Runs the jobs of the plugins when they're due

    :param jobs: the jobs of all plugins, with a function running one under its plugin's lock
    :param housekeeping: called every MAX_SLEEP, e.g. to expire watches
    """

    def __init__(self, jobs: Callable[[], list[tuple[Job, Callable[[Job], Awaitable[None]]]]], housekeeping: Callable[[], None]):
        self.__jobs = jobs
        self.__housekeeping: Callable[[], None] = housekeeping
        self.__wake: asyncio.Event = asyncio.Event()
        self.__task: asyncio.Task | None = None
        # names of jobs that have been started and aren't done yet
        self.__running: set[str] = set()
        self.__tasks: set[asyncio.Task] = set()
        # when a job was started last, and how often since its next run wasn't later than that
        self.__started: dict[str, tuple[datetime.datetime, int]] = {}

    @property
    def tasks(self) -> set[asyncio.Task]:
        """The jobs running"""
        return set(self.__tasks)

    @property
    def running(self) -> bool:
        return self.__task is not None and not self.__task.done()

    def start(self) -> None:
        if not self.running:
            self.__task = asyncio.create_task(self.__loop(), name="scheduler")

    async def stop(self) -> None:
        """Stop starting jobs; those running are left to the caller"""

        if self.__task:
            self.__task.cancel()
            try:
                await self.__task
            except asyncio.CancelledError:
                pass
            self.__task = None

    def wake(self) -> None:
        """Check the jobs again, e.g. after a plugin may have added one"""
        self.__wake.set()

    async def __loop(self) -> None:
        last_housekeeping: datetime.datetime = now()
        while True:
            self.__wake.clear()
            current: datetime.datetime = now()
            if current - last_housekeeping >= MAX_SLEEP:
                last_housekeeping = current
                try:
                    self.__housekeeping()
                except Exception:
                    logger.critical("Housekeeping of the plugins failed:", exc_info=True)
            next_run: datetime.datetime = last_housekeeping + MAX_SLEEP
            try:
                jobs = self.__jobs()
            except Exception:
                logger.critical("Could not collect the timers of the plugins:", exc_info=True)
                jobs = []
            # after collecting them: jobs due right away are due at the time they're collected
            current = now()
            names: set[str] = {job.name for job, run in jobs} | self.__running
            self.__started = {name: value for name, value in self.__started.items() if name in names}
            for job, run in jobs:
                if job.name in self.__running:
                    continue
                started, again = self.__started.get(job.name, (None, 0))
                again = again + 1 if started and job.due <= started <= current else 0
                if again > MAX_AGAIN and current < started + MAX_SLEEP:
                    # it would run again and again
                    if again == MAX_AGAIN + 1:
                        logger.error(
                            f"{job.name} is due at {job.due} again and again, though it has run at {started}: running it every {MAX_SLEEP.seconds} s only"
                        )
                        self.__started[job.name] = started, again
                    next_run = min(next_run, started + MAX_SLEEP)
                    continue
                if job.due <= current:
                    self.__started[job.name] = current, again
                    self.__running.add(job.name)
                    task: asyncio.Task = asyncio.create_task(self.__run(job, run))
                    self.__tasks.add(task)
                    task.add_done_callback(self.__tasks.discard)
                else:
                    next_run = min(next_run, job.due)
            timeout: float = max((next_run - now()).total_seconds(), 0.05)
            try:
                await asyncio.wait_for(self.__wake.wait(), timeout)
            except TimeoutError:
                pass

    async def __run(self, job: Job, run: Callable[[Job], Awaitable[None]]) -> None:
        try:
            await run(job)
        except Exception:
            logger.critical(f"Timer {job.name} failed:", exc_info=True)
        finally:
            self.__running.discard(job.name)
            # its next run may be due before the scheduler would wake up
            self.wake()
