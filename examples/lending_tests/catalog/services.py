"""The stand-in's implementation of ``catalog.v1``."""

from catalog.contracts import Isbn, Title
from neolith import CallContext, ContractError

ISBN = "9780000000002"


def _answer(isbn: str, copies_free: int) -> Title:
    if isbn != ISBN:
        raise ContractError(isbn, "the test asked for this error")
    return Title(isbn=isbn, name="A title", copies_free=copies_free)


class CatalogStandIn:
    """Knows one title, ``ISBN``, with two free copies. A call about any other
    ISBN fails with the error kind the ISBN spells, such as ``conflict``, so a
    test picks the outcome in the URL and the stand-in keeps no state.

    Two kinds cannot be picked: ``unavailable`` and ``timeout`` come from a
    host or a transport, never from an action. Raised here, either would reach
    lending as ``internal``.
    """

    def find(self, request: Isbn, ctx: CallContext) -> Title:
        """Return the title with both copies free."""
        return _answer(request.isbn, copies_free=2)

    def hold(self, request: Isbn, ctx: CallContext) -> Title:
        """Return the title with one copy left."""
        return _answer(request.isbn, copies_free=1)
