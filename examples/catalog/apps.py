"""The catalog app's declaration."""

from catalog.contracts import Catalog
from neolith import NeolithAppConfig, Provided


class CatalogConfig(NeolithAppConfig):
    """Catalog provides ``catalog.v1`` and keeps its titles in a database of
    its own. Lending sends no principal, so it lists none.
    """

    name = "catalog"
    label = "catalog"
    provides = (
        Provided(
            Catalog,
            implementation="catalog.services.CatalogService",
            principal_from=(),
        ),
    )
    resources = ("database",)
    default_auto_field = "django.db.models.AutoField"
