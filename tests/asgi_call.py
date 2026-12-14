"""Call Django's ASGI handler with the loosely typed scope and messages the
tests build, typed once here as the handler's signature asks.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

from django.core.handlers.asgi import ASGIHandler

if TYPE_CHECKING:
    from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, HTTPScope


async def call_asgi(
    scope: Mapping[str, Any],
    receive: Callable[[], Awaitable[Mapping[str, Any]]],
    send: Callable[[Mapping[str, Any]], Awaitable[None]],
) -> None:
    """Run one request through ``ASGIHandler``."""
    await ASGIHandler()(
        cast("HTTPScope", scope),
        cast("ASGIReceiveCallable", receive),
        cast("ASGISendCallable", send),
    )
