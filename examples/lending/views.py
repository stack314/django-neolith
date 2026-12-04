"""Lending's views: each calls catalog through ``catalog.v1`` and nothing else
of catalog.
"""

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET, require_POST
from pydantic import BaseModel

from catalog.contracts import Isbn, Title
from neolith import ContractError, connect

_CATALOG = connect("catalog.v1")

# The status of a contract error: the standard kinds a caller can meet here.
_STATUS = {"not_found": 404, "conflict": 409, "unavailable": 503}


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
