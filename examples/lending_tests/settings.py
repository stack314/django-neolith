"""The host lending is tested in: lending, and a stand-in that provides
``catalog.v1`` in catalog's place.

pytest reads this module through ``DJANGO_SETTINGS_MODULE``, so it calls
``build_settings`` itself. The modules in ``hosts/`` do not: the ``neolith``
command line calls it for them.
"""

import secrets

from neolith.host import build_settings

# Nothing is signed or stored with this key; a fresh one per process keeps a
# key out of the source (K9).
SECRET_KEY = secrets.token_urlsafe(50)
MIDDLEWARE = [
    "neolith.middleware.RootMiddleware",
    "neolith.middleware.PrincipalMiddleware",
]
ROOT_URLCONF = "lending.urls"
USE_TZ = True
# As in hosts/one_host.py: nothing calls this host over HTTP, so it lists no
# caller backend.
SILENCED_SYSTEM_CHECKS = ["neolith.W004"]
NEOLITH: dict[str, object] = {}

globals().update(build_settings(["lending_tests.catalog", "lending"], globals()))
