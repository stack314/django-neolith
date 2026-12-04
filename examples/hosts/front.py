"""Both at once, the host in front (C): lending alone, which lists the hosts
that serve catalog in the order it prefers, in ``$EXAMPLE_CATALOG_URLS``
(origins, comma-separated). An idempotent call moves to the next when one is
unavailable; one that is not idempotent does not move, and says so in the log.

Run from the ``examples`` directory, with ``EXAMPLE_LENDING_SECRET`` and
``EXAMPLE_CATALOG_URLS`` set:
``neolith run lending --settings hosts.front``.
"""

import logging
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
        "with, and the catalog hosts accept. Make one for a run with "
        "python -c 'import secrets; print(secrets.token_urlsafe(32))'"
    )
CATALOG_URLS = [
    url.strip()
    for url in os.environ.get("EXAMPLE_CATALOG_URLS", "").split(",")
    if url.strip()
]
if not CATALOG_URLS:
    raise ImproperlyConfigured(
        "EXAMPLE_CATALOG_URLS is not set: it lists the origins of the hosts "
        "that serve catalog, in the order to try them, such as "
        "http://127.0.0.1:8000,http://127.0.0.1:8001"
    )


class OnlyRouting(logging.Filter):
    """Pass the lines of the ``neolith`` logger itself, the routing and
    transport lines. The host's own lines go to ``neolith.host``, which the
    command line prints with the handler it attached there.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Keep a record of the ``neolith`` logger itself."""
        return record.name == "neolith"


# The routing lines are logged at INFO to the "neolith" logger, which the
# command line does not print; this prints them on standard error. The handler
# hangs on the root logger: naming "neolith" here would make Django's
# dictConfig remove the handler the command line attached to "neolith.host",
# and the host's own warnings, W002 among them, would stop printing.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"routing": {"()": "hosts.front.OnlyRouting"}},
    "formatters": {"plain": {"format": "neolith: routing: %(message)s"}},
    "handlers": {
        "routing": {
            "class": "logging.StreamHandler",
            "formatter": "plain",
            "filters": ["routing"],
        }
    },
    "root": {"handlers": ["routing"], "level": "INFO"},
}

NEOLITH: dict[str, object] = {
    "REMOTE_PROVIDERS": {
        "catalog.v1": [
            {
                "BACKEND": "neolith.transports.HTTPTransport",
                "OPTIONS": {"url": url},
            }
            for url in CATALOG_URLS
        ],
    },
    "SIGNING_SECRETS": {"lending": {"KEY_ID": "lending-1", "SECRET": LENDING_SECRET}},
}
# Failover needs a policy and two or more providers, which neolith checks
# against each other; one origin alone, once catalog has moved, takes none.
if len(CATALOG_URLS) > 1:
    NEOLITH["ROUTING_POLICIES"] = {"catalog.v1": "local-first"}
