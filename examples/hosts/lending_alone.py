"""Detached, the caller: lending alone, which calls ``catalog.v1`` over HTTP at
the host ``EXAMPLE_CATALOG_URL`` names.

Run from the ``examples`` directory, with ``EXAMPLE_LENDING_SECRET`` and
``EXAMPLE_CATALOG_URL`` set:
``neolith run lending --settings hosts.lending_alone``.
"""

import os
import secrets

from django.core.exceptions import ImproperlyConfigured

# Nothing is signed or stored with this key, since the host keeps no sessions;
# a fresh one per process keeps a key out of the source (K9).
SECRET_KEY = secrets.token_urlsafe(50)
ALLOWED_HOSTS = ["127.0.0.1", "[::1]", "localhost"]
MIDDLEWARE = [
    "neolith.middleware.RootMiddleware",
    "neolith.middleware.PrincipalMiddleware",
]
ROOT_URLCONF = "lending.urls"
USE_TZ = True

LENDING_SECRET = os.environ.get("EXAMPLE_LENDING_SECRET")
if not LENDING_SECRET:
    raise ImproperlyConfigured(
        "EXAMPLE_LENDING_SECRET is not set: it is the key lending signs its calls "
        "with, and the catalog host accepts. Make one for a run with "
        "python -c 'import secrets; print(secrets.token_urlsafe(32))'"
    )
CATALOG_URL = os.environ.get("EXAMPLE_CATALOG_URL")
if not CATALOG_URL:
    raise ImproperlyConfigured(
        "EXAMPLE_CATALOG_URL is not set: it is the origin of the host that "
        "serves catalog, such as http://127.0.0.1:8001"
    )

# Lending provides no contract, so no call arrives here and the host needs no
# caller backend.
NEOLITH = {
    "REMOTE_PROVIDERS": {
        "catalog.v1": [
            {
                "BACKEND": "neolith.transports.HTTPTransport",
                "OPTIONS": {"url": CATALOG_URL},
            }
        ],
    },
    "SIGNING_SECRETS": {"lending": {"KEY_ID": "lending-1", "SECRET": LENDING_SECRET}},
}
