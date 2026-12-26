"""File modes as each system reports them."""

import os
import stat


def mode_here(mode: int) -> int:
    """The permission bits this system reports for a file given `mode`.

    POSIX keeps all of them. Windows keeps one, the read-only attribute, and
    reports a file as 0o444 or 0o666.
    """
    if os.name != "nt":
        return mode
    return 0o666 if mode & stat.S_IWRITE else 0o444
