"""Detached, the provider: catalog alone, which serves ``catalog.v1`` over HTTP
to the callers its caller backend admits.

Run from the ``examples`` directory, with ``EXAMPLE_LENDING_SECRET`` set:
``neolith run catalog --settings hosts.catalog_alone``.
"""

import os
import secrets
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

# Nothing is signed or stored with this key, since the host keeps no sessions;
# a fresh one per process keeps a key out of the source (K9).
SECRET_KEY = secrets.token_urlsafe(50)
ALLOWED_HOSTS = ["127.0.0.1", "[::1]", "localhost"]
MIDDLEWARE = [
    "neolith.middleware.RootMiddleware",
    "neolith.middleware.PrincipalMiddleware",
]
# Catalog's contract paths are the host's own; it holds no lending, so it has
# no other URL.
ROOT_URLCONF = "empty_urls"
USE_TZ = True

LENDING_SECRET = os.environ.get("EXAMPLE_LENDING_SECRET")
if not LENDING_SECRET:
    raise ImproperlyConfigured(
        "EXAMPLE_LENDING_SECRET is not set: it is the key lending signs its calls "
        "with, and this host accepts. Make one for a run with "
        "python -c 'import secrets; print(secrets.token_urlsafe(32))'"
    )

DATA = Path(os.environ.get("EXAMPLE_DATA") or ".data").resolve()
DATA.mkdir(parents=True, exist_ok=True)

NEOLITH = {
    "DATABASES": {
        "catalog": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(DATA / "catalog.sqlite3"),
        },
    },
    # The development backend: it checks the token lending signs with the key
    # it holds for "lending". Production interop needs another (ADR 0027).
    "CALLER_BACKENDS": [
        {
            "BACKEND": "neolith.callers.SharedSecretBackend",
            "OPTIONS": {"secrets": {"lending": {"lending-1": LENDING_SECRET}}},
        }
    ],
}
