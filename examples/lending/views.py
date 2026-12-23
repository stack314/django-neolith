"""Lending's views: each calls catalog through ``catalog.v1`` and nothing else
of catalog.
"""

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET, require_POST
from pydantic import BaseModel

from catalog.contracts import Isbn, Title
from neolith import ContractError, connect

_CATALOG = connect("catalog.v1")

# The status of each kind of contract error the browser is told as it is. Any
# other answers 502: a kind lending does not know, or a call catalog refused
# because of lending, such as one signed with a key it does not accept, where a
# 401 or 403 would tell the browser that its own credentials failed.
_STATUS = {
    "not_found": 404,
    "conflict": 409,
    "internal": 500,
    "unavailable": 503,
    "timeout": 504,
}


def _failed(error: ContractError) -> JsonResponse:
    return JsonResponse({"kind": error.kind}, status=_STATUS.get(error.kind, 502))


def _shown(title: BaseModel | None) -> JsonResponse:
    if not isinstance(title, Title):
        raise TypeError("catalog.v1 answered with something other than a Title")
    return JsonResponse(title.model_dump())


@require_GET
def title(request: HttpRequest, isbn: str) -> JsonResponse:
    """Show a title."""
    try:
        return _shown(_CATALOG.find(Isbn(isbn=isbn)))
    except ContractError as error:
        return _failed(error)


@require_POST
def hold(request: HttpRequest, isbn: str) -> JsonResponse:
    """Take a copy of a title."""
    try:
        return _shown(_CATALOG.hold(Isbn(isbn=isbn)))
    except ContractError as error:
        return _failed(error)
