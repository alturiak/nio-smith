"""
Reading and writing images in a thread of their own, as they may come from anybody: one after another, so that many at once
neither fill the memory nor keep the threads plugins and lookups of names need
"""

import asyncio
import io
import time
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from PIL import Image

T = TypeVar("T")

MAX_PIXELS: int = 50_000_000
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
        self.__end: float = time.thread_time() + MAX_SECONDS
        self.__reads: int = 0

    def read(self, size: int | None = -1, /) -> bytes:
        if self.limited:
            self.__reads += 1
            if self.__reads > MAX_READS or time.thread_time() > self.__end:
                raise ValueError(f"it takes too long to read: {self.__reads} pieces, at most {MAX_READS} and {MAX_SECONDS} seconds")
        return super().read(size)


def read(data: bytes) -> Image.Image:
    """
    :return: the image, already decoded: the event loop would have to do it otherwise, and damaged ones are only noticed then
    :raises Exception: if it isn't an image of a known format, is damaged, too large or takes too long. Pillow raises many kinds
    """

    if data.startswith(b"\xff\xd8") and data.count(b"Exif\0\0") > MAX_EXIF_SEGMENTS:
        raise ValueError("it has too many EXIF segments")
    file: LimitedFile = LimitedFile(data)
    image: Any = Image.open(file, formats=FORMATS)
    if image.width * image.height > MAX_PIXELS:
        raise ValueError(f"{image.width}x{image.height} is too large")
    if image.format in ("JPEG", "MPO"):
        image.decodermaxblock = JPEG_BLOCK
    image.load()
    # plugins may read more pictures of an animated image, in other threads
    file.limited = False
    return image
