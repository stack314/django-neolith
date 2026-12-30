"""The WSGI application of the host that the environment names.

A WSGI server is given ``neolith.wsgi:application``, with two variables in its
environment:

- ``NEOLITH_APPS``: the import paths of the hosted apps, separated by commas,
  as in ``<pkg>.<app>,<pkg>.<app>``, with no space;
- ``NEOLITH_SETTINGS``: the module that holds the deployer's settings, the one
  ``neolith run`` takes as ``--settings``.

``DJANGO_SETTINGS_MODULE`` is left unset: a host built by a settings module is
served by Django's own ``get_wsgi_application()``.

Importing this module builds and boots the host, as ``neolith run`` does, so
import it in a server process only. A host that is refused raises
``ImproperlyConfigured`` from the import, and the server gets no application.
One process hosts one set of apps: ``neolith.wsgi`` and ``neolith.asgi`` may
both be imported in it, with the same two values, and a build that failed is
raised again by every later import of either (ADR 0041 Decision 2).
"""

from neolith import _entry

# First: an import of this module that waits already cannot be refused.
_entry.building(__name__)

from django.core.handlers.wsgi import WSGIHandler  # noqa: E402

__all__ = ["application"]

#: Django's own ``WSGIHandler`` for the host.
application: WSGIHandler = _entry.application(__name__, WSGIHandler)
