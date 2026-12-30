"""
BlurHash encoder (https://blurha.sh, algorithm: https://github.com/woltapp/blurhash/blob/master/Algorithm.md).
Clients show the blurred placeholder it describes while an image is loading. Implemented here, as the libraries
available either need to be compiled or install themselves under the same module name.
"""

import math

from PIL import Image

BASE83: str = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~"
# the hash only describes a few colour gradients, a small image gives practically the same result much faster
MAX_SIZE: int = 64
# large images are made smaller in two steps, the first without a copy of all pixels in RGB, which could take 200 MB
FIRST_SIZE: int = 1024

# linear intensity of each sRGB channel value
_SRGB_TO_LINEAR: list[float] = [v / 255 / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in range(256)]


def _base83(value: int, length: int) -> str:
    return "".join(BASE83[(value // 83 ** (length - 1 - index)) % 83] for index in range(length))


def _linear_to_srgb(value: float) -> int:
    value = max(0.0, min(1.0, value))
    if value <= 0.0031308:
        return int(value * 12.92 * 255 + 0.5)
    return int((1.055 * value ** (1 / 2.4) - 0.055) * 255 + 0.5)


def _sign_pow(value: float, exponent: float) -> float:
    return math.copysign(abs(value) ** exponent, value)


def encode(image: Image.Image, x_components: int = 4, y_components: int = 3) -> str:
    """
    :param image: the image to describe
    :param x_components: number of horizontal colour gradients, 1..9
    :param y_components: number of vertical colour gradients, 1..9
    :return: the BlurHash of the image
    """

    if not 1 <= x_components <= 9 or not 1 <= y_components <= 9:
        raise ValueError("BlurHash needs between 1 and 9 components in each direction")

    if max(image.size) > FIRST_SIZE:
        image = image.resize((min(image.width, FIRST_SIZE), min(image.height, FIRST_SIZE)), Image.Resampling.NEAREST)
    image = image.convert("RGB")
    image.thumbnail((MAX_SIZE, MAX_SIZE))
    width, height = image.size
    # red, green and blue of each pixel, row by row
    pixels: bytes = image.tobytes()

    factors: list[tuple[float, float, float]] = []
    for j in range(y_components):
        cos_y: list[float] = [math.cos(math.pi * j * y / height) for y in range(height)]
        for i in range(x_components):
            cos_x: list[float] = [math.cos(math.pi * i * x / width) for x in range(width)]
            r = g = b = 0.0
            for y in range(height):
                row: int = y * width * 3
                for x in range(width):
                    basis: float = cos_x[x] * cos_y[y]
                    offset: int = row + x * 3
                    r += basis * _SRGB_TO_LINEAR[pixels[offset]]
                    g += basis * _SRGB_TO_LINEAR[pixels[offset + 1]]
                    b += basis * _SRGB_TO_LINEAR[pixels[offset + 2]]
            scale: float = (1 if i == 0 and j == 0 else 2) / (width * height)
            factors.append((r * scale, g * scale, b * scale))

    dc, ac = factors[0], factors[1:]
    result: str = _base83((x_components - 1) + (y_components - 1) * 9, 1)

    if ac:
        actual_maximum: float = max(abs(value) for factor in ac for value in factor)
        quantised_maximum: int = int(max(0, min(82, math.floor(actual_maximum * 166 - 0.5))))
        maximum: float = (quantised_maximum + 1) / 166
        result += _base83(quantised_maximum, 1)
    else:
        maximum = 1.0
        result += _base83(0, 1)

    result += _base83((_linear_to_srgb(dc[0]) << 16) + (_linear_to_srgb(dc[1]) << 8) + _linear_to_srgb(dc[2]), 4)
    for factor in ac:
        quantised: list[int] = [int(max(0, min(18, math.floor(_sign_pow(value / maximum, 0.5) * 9 + 9.5)))) for value in factor]
        result += _base83(quantised[0] * 19 * 19 + quantised[1] * 19 + quantised[2], 2)
    return result
