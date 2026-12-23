"""The settings module Django is pointed at while a host named by its apps
reads the deployer's module and the apps' declarations, before settings exist
(ADR 0022 Decision 1). Importing it raises, so a read of a setting then is
refused by name, instead of with Django's advice to set
``DJANGO_SETTINGS_MODULE``, which names no such host.
"""

from neolith._configure import EarlyRead

raise EarlyRead
