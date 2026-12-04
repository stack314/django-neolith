"""Catalog's implementation of ``catalog.v1``."""

from django.db.models import F

from catalog.contracts import Isbn
from catalog.contracts import Title as Record
from catalog.models import Title
from neolith import CallContext, ContractError


def _record(row: Title) -> Record:
    return Record(isbn=row.isbn, name=row.name, copies_free=row.copies_free)


class CatalogService:
    """Answers ``catalog.v1`` from catalog's database."""

    def find(self, request: Isbn, ctx: CallContext) -> Record:
        """Return the title, or fail with ``not_found``."""
        row = Title._default_manager.filter(isbn=request.isbn).first()
        if row is None:
            raise ContractError("not_found", f"no title has the ISBN {request.isbn}")
        return _record(row)

    def hold(self, request: Isbn, ctx: CallContext) -> Record:
        """Take one free copy; the update is one statement, so two holds
        never take the same copy.
        """
        taken = Title._default_manager.filter(
            isbn=request.isbn, copies_free__gt=0
        ).update(copies_free=F("copies_free") - 1)
        row = Title._default_manager.filter(isbn=request.isbn).first()
        if row is None:
            raise ContractError("not_found", f"no title has the ISBN {request.isbn}")
        if not taken:
            raise ContractError("conflict", f"no copy of {row.name} is free")
        return _record(row)
