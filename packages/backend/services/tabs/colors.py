"""The color of a tab: a hue from the palette that VS Code windows use."""

from __future__ import annotations

import math
import random
import re
from collections.abc import Callable, Sequence

# The same list as `INTENT_PALETTE` in the extension (`src/core/intents/colors.ts`);
# `tests/test_tabs.py` compares the two.
PALETTE = ("#1f6f43", "#1f4f8f", "#6b3fa0", "#1f7a7a",
           "#5a6a1f", "#8f4a1f", "#8f1f3f", "#8f1f7a")


def choose_color(on_the_bar: Sequence[str | None],
                 pick: Callable[[Sequence[str]], str] = random.choice) -> str:
    """Choose a color for a tab that joins the active row.

    It's the free color whose hue is farthest from the hues already on the bar,
    so tabs are easy to tell apart. The first tab gets a random one, and
    when every color is taken, the one used least.
    """
    taken = [color.lower() for color in on_the_bar if color]
    hues = [angle for color in taken if (angle := hue(color)) is not None]
    free = [color for color in PALETTE if color not in taken]
    if not free:
        return min(PALETTE, key=taken.count)
    if not hues:
        return pick(free)
    return max(free, key=lambda color: min(_distance(hue(color), other) for other in hues))


def hue(color: str) -> float | None:
    """The OKLCH hue of `#rrggbb` in degrees: the frame of a window keeps this hue."""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        return None
    r, g, b = (_linear(int(color[i:i + 2], 16) / 255) for i in (1, 3, 5))
    # `math.cbrt` needs Python 3.11; nothing here is negative.
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
    b = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
    return math.degrees(math.atan2(b, a)) % 360


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _distance(one: float, other: float) -> float:
    gap = abs(one - other) % 360
    return min(gap, 360 - gap)
