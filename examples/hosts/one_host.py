"""Attached: catalog and lending in one process, which calls catalog in-process.

Run from the ``examples`` directory:
``neolith run catalog lending --settings hosts.one_host``.
"""

import os
import secrets
from pathlib import Path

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
# Nothing calls this host over HTTP, so it lists no caller backend and needs no
# secret; W004 would say that a host that provides a contract takes no call.
SILENCED_SYSTEM_CHECKS = ["neolith.W004"]

DATA = Path(os.environ.get("EXAMPLE_DATA") or ".data").resolve()
DATA.mkdir(parents=True, exist_ok=True)

NEOLITH = {
    "DATABASES": {
        "catalog": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(DATA / "catalog.sqlite3"),
        },
    },
}
