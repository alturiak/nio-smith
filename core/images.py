"""
Reading and writing images in a thread of their own, as they may come from anybody: one after another, so that many at once
neither fill the memory nor keep the threads plugins and lookups of names need. What they take together is limited as well, as
plugins hold them until they're sent.
"""

import asyncio
import gc
import io
import threading
import time
import warnings
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from PIL import Image

from core import webfetch

T = TypeVar("T")

MAX_PIXELS: int = 50_000_000
# bytes all fetched images may take together, until the plugins let go of them, and so also a single one: 520 MB, as much as the
# largest JPEG may take while it's read. Afterwards it takes 200 MB
MAX_MEMORY: int = 10 * MAX_PIXELS + webfetch.MAX_BYTES
# seconds an image waits for others to be let go of. A plugin may hold several, so waiting without an end could be forever
MAX_WAIT: float = 60
# how many images are downloaded and read at once, others wait: each may have 20 MB before its size is known
FETCHES: asyncio.Semaphore = asyncio.Semaphore(5)
# how many images are written and uploaded at once: the file may be larger than the one fetched, and is there several times then
UPLOADS: asyncio.Semaphore = asyncio.Semaphore(2)
# the only formats of downloaded images which are read: Pillow knows many more, and files from the web could reach the code of each
FORMATS: tuple[str, ...] = ("JPEG", "PNG", "GIF", "WEBP")
# processor time for reading an image, files made for it take hours. Large photos take about 2 seconds
MAX_SECONDS: float = 10
# how often Pillow may read from the file meanwhile, it keeps what it has read. Images of 20 MB usually take less than 5000 times
MAX_READS: int = 500_000
# EXIF data is split into segments of 64 kB, and each picture within a JPEG has its own. Pillow joins them one by one
MAX_EXIF_SEGMENTS: int = 16
# how much of a JPEG is decoded before the time is checked again: a progressive one may have thousands of scans in 64 kB
JPEG_BLOCK: int = 4096

# Pillow warns about each broken entry of an image's metadata, a prepared file would fill the bot's log with it
warnings.filterwarnings("ignore", module="PIL")

THREAD: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="images")


async def in_thread(function: Callable[..., T], *args: Any) -> T:
    return await asyncio.get_running_loop().run_in_executor(THREAD, function, *args)


class LimitedFile(io.BytesIO):
    """Pillow reads images piece by piece, so it's stopped at the next piece once it has taken too long"""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.limited: bool = True
        self.__reads: int = 0
        self.start()

    def start(self) -> None:
        """Start counting the time, which includes that of other images read in the same thread"""

        self.__end: float = time.thread_time() + MAX_SECONDS

    def read(self, size: int | None = -1, /) -> bytes:
        if self.limited:
            self.__reads += 1
            if self.__reads > MAX_READS or time.thread_time() > self.__end:
                raise ValueError(f"it takes too long to read: {self.__reads} pieces, at most {MAX_READS} and {MAX_SECONDS} seconds")
        return super().read(size)


class Memory:
    """What all fetched images take together. Plugins may let go of them in any thread"""

    def __init__(self) -> None:
        self.used: int = 0
        # one the same thread may take again: Python may let go of images at any moment, also while it's held here
        self.__lock: threading.RLock = threading.RLock()

    def take(self, size: int) -> bool:
        with self.__lock:
            if self.used + size > MAX_MEMORY:
                return False
            self.used += size
            return True

    def give_back(self, size: int) -> None:
        with self.__lock:
            self.used -= size

    async def wait_for(self, size: int) -> None:
        """
        Take memory, once there's enough
        :raises ValueError: if there never is, or not in time
        """

        if self.take(size):
            return
        if size > MAX_MEMORY:
            raise ValueError(f"it takes {size} bytes of memory, at most {MAX_MEMORY}")
        # some may only be held by errors which refer to themselves, Python lets go of these from time to time
        await in_thread(gc.collect)
        end: float = time.monotonic() + MAX_WAIT
        while not self.take(size):
            if time.monotonic() > end:
                raise ValueError(f"it takes {size} bytes of memory, others still take {self.used} of {MAX_MEMORY}")
            await asyncio.sleep(0.05)


MEMORY: Memory = Memory()


def memory_of(image: Any, file_size: int) -> tuple[int, int]:
    """:return: how many bytes Pillow takes at most while it reads an image, and how many as long as the image is there"""

    pixels: int = image.width * image.height
    kept: int = 1 if image.mode in ("1", "L", "P") else 4
    reading: int = kept
    if image.format == "WEBP":
        # libwebp has two pictures of its own, also for images which aren't animated
        reading, kept = 16, 12 if image.is_animated else 4
    elif image.format in ("JPEG", "MPO"):
        # a JPEG of several scans, e.g. a progressive one, is kept as a whole meanwhile: 2 bytes for each value, 3 values per pixel
        reading += 2 * len(image.getbands())
    elif image.format == "GIF" or image.is_animated:
        # as soon as a plugin reads its second picture
        reading = kept = 12
    return pixels * reading + file_size, pixels * kept + file_size


def open_image(data: bytes) -> Any:
    """
    :return: the image, not decoded yet
    :raises Exception: see read()
    """

    if data.startswith(b"\xff\xd8") and data.count(b"Exif\0\0") > MAX_EXIF_SEGMENTS:
        raise ValueError("it has too many EXIF segments")
    image: Any = Image.open(LimitedFile(data), formats=FORMATS)
    if image.width * image.height > MAX_PIXELS:
        raise ValueError(f"{image.width}x{image.height} is too large")
    if image.format in ("JPEG", "MPO"):
        image.decodermaxblock = JPEG_BLOCK
    return image


def load(image: Any) -> Image.Image:
    file: Any = image.fp
    file.start()
    image.load()
    # plugins may read more pictures of an animated image, in other threads
    file.limited = False
    if image.format == "WEBP" and not image.is_animated:
        # without libwebp's own pictures, which take twice as much as the image
        plain: Image.Image = image.copy()
        plain.format = image.format
        return plain
    return image


async def read(data: bytes) -> Image.Image:
    """
    Read an image, once there's enough memory for it
    :return: the image, already decoded: the event loop would have to do it otherwise, and damaged ones are only noticed then
    :raises Exception: if it isn't an image of a known format, is damaged, too large or takes too long. Pillow raises many kinds
    """

    image: Any = await in_thread(open_image, data)
    reading, kept = memory_of(image, len(data))
    await MEMORY.wait_for(reading)
    held: int = 0
    try:
        image = await in_thread(load, image)
        weakref.finalize(image, MEMORY.give_back, kept).atexit = False
        held = kept
    finally:
        MEMORY.give_back(reading - held)
    return image
