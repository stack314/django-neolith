"""The thread Boot reads the schema on, and the refusal kept on it.

The thread that builds the host waits for this one (``neolith._boot``). When a
server module (``neolith.wsgi`` or ``neolith.asgi``) builds it, an import of
either on the reading thread, such as by a migration, would wait for the build
in turn, so ``neolith._entry`` asks ``here`` and refuses it.

This is a module of its own, which imports nothing but the standard library:
``neolith._entry`` is loaded before the deployer's module, and Boot, with what
it takes from Django, only after it.

State the module owns (CONTRIBUTING K6): the reading thread, while it reads,
with the refusal of a server module imported on it, until Boot takes it. Only
that thread changes or reads its own entry.
"""

import contextlib
import threading
from collections.abc import Iterator
from typing import Final

__all__ = ["here", "keep", "take", "thread"]

_READING: Final[dict[int, Exception | None]] = {}


@contextlib.contextmanager
def thread() -> Iterator[None]:
    """Make this thread the reading one until the block ends."""
    _READING[threading.get_ident()] = None
    try:
        yield
    finally:
        del _READING[threading.get_ident()]


def here() -> bool:
    """Whether this thread is the reading one."""
    return threading.get_ident() in _READING


def keep(error: Exception) -> None:
    """Keep ``error``, the refusal of a server module imported on this thread,
    the reading one, so that Boot reports it whatever becomes of the exception:
    Python 3.12 drops one raised while an ``import`` statement looks at a
    module.
    """
    _READING[threading.get_ident()] = error


def take() -> Exception | None:
    """The refusal kept on this thread, which is then kept no longer."""
    if not here():
        return None
    refused = _READING[threading.get_ident()]
    _READING[threading.get_ident()] = None
    return refused
