"""Lending's views, called through Django's test client. Each call they make
to ``catalog.v1`` is answered by the stand-in.
"""
# ruff: noqa: S101

import pytest
from django.test import Client

from lending_tests.catalog.services import ISBN


def test_a_title_is_shown(client: Client) -> None:
    """The view answers with the title ``find`` returned."""
    reply = client.get(f"/titles/{ISBN}")
    assert reply.status_code == 200
    assert reply.json() == {"isbn": ISBN, "name": "A title", "copies_free": 2}


def test_a_hold_takes_a_copy(client: Client) -> None:
    """The view answers with the title ``hold`` returned."""
    reply = client.post(f"/holds/{ISBN}")
    assert reply.status_code == 200
    assert reply.json() == {"isbn": ISBN, "name": "A title", "copies_free": 1}


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("not_found", 404),
        ("conflict", 409),
        ("internal", 500),
        ("permission_denied", 502),
    ],
)
def test_an_error_of_catalog_has_a_status(
    client: Client, kind: str, status: int
) -> None:
    """Each view turns the error kind into the status the browser gets."""
    for reply in (client.get(f"/titles/{kind}"), client.post(f"/holds/{kind}")):
        assert reply.status_code == status
        assert reply.json() == {"kind": kind}
