"""Named hues of BB tabs. A window can change its mood without moving a hue."""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence

# Measure separation in Joy, even if the requesting window is wearing Ink.
# Two clients can share the bar while using different appearances.
JOY = {
    "red": "#8d232c", "orange": "#ca6e30", "yellow": "#fac62e", "green": "#22814b",
    "teal": "#105458", "blue": "#316ab8", "purple": "#502572", "pink": "#b2447b",
    "lilac": "#b397db", "navy": "#0c1371", "forest": "#003c0d",
}
PALETTE = tuple(JOY)
PRIMARY = PALETTE[:8]


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _oklab(color: str) -> tuple[float, float, float]:
    r, g, b = (_linear(int(color[i:i + 2], 16) / 255) for i in (1, 3, 5))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


_LAB = {name: _oklab(code) for name, code in JOY.items()}


def choose_color(on_the_bar: Sequence[str | None],
                 pick: Callable[[Sequence[str]], str] = random.choice) -> str:
    """Maximize distance to the nearest occupied color, including pins.

    Exhaust the primary colors first, then the reserve. Only repeat after
    all eleven have been used, preferring the least frequent color.
    """
    taken = [name for name in on_the_bar if name in _LAB]
    if not taken:
        return pick(PRIMARY)
    free = [name for name in PRIMARY if name not in taken] or [name for name in PALETTE if name not in taken]
    if not free:
        return min(PALETTE, key=taken.count)
    return max(free, key=lambda name: min(math.dist(_LAB[name], _LAB[other]) for other in taken))
