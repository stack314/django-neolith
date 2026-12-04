"""Both at once, the first host (A): catalog and lending attached, so lending
calls catalog in-process, and catalog also served over HTTP for the hosts that
list this one, as every host serves the contracts it provides.

It shares one catalog database with ``hosts.catalog_alone``, in
``$EXAMPLE_DATA``: migrate it once, from either, before starting both.

Run from the ``examples`` directory, with ``EXAMPLE_LENDING_SECRET`` set:
``neolith run catalog lending --settings hosts.primary``.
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
ROOT_URLCONF = "lending.urls"
USE_TZ = True

LENDING_SECRET = os.environ.get("EXAMPLE_LENDING_SECRET")
if not LENDING_SECRET:
    raise ImproperlyConfigured(
        "EXAMPLE_LENDING_SECRET is not set: it is the key the front host signs "
        "its calls with, and this host accepts. Make one for a run with "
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
    # The development backend: it checks the token the front host signs with
    # the key it holds for "lending". Production interop needs another
    # (ADR 0027).
    "CALLER_BACKENDS": [
        {
            "BACKEND": "neolith.callers.SharedSecretBackend",
            "OPTIONS": {"secrets": {"lending": {"lending-1": LENDING_SECRET}}},
        }
    ],
}
