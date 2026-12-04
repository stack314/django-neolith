"""The contract catalog provides: interfaces and records only."""

from typing import Protocol

from pydantic import BaseModel

from neolith import action, contract


class Isbn(BaseModel):
    """The title a call is about."""

    isbn: str


class Title(BaseModel):
    """A title and the copies on the shelf."""

    isbn: str
    name: str
    copies_free: int


@contract("catalog.v1")
class Catalog(Protocol):
    """The titles of the library."""

    @action(idempotent=True)
    def find(self, request: Isbn) -> Title:
        """Return the title, or fail with ``not_found``."""
        ...

    @action
    def hold(self, request: Isbn) -> Title:
        """Take one free copy and return the title as it stands, or fail with
        ``not_found``, or with ``conflict`` when no copy is free.
        """
        ...
