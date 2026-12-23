"""The stand-in's declaration: it provides what catalog provides."""

from catalog.contracts import Catalog
from neolith import NeolithAppConfig, Provided


class CatalogConfig(NeolithAppConfig):
    """The stand-in provides ``catalog.v1`` and needs no database."""

    name = "lending_tests.catalog"
    label = "catalog"
    provides = (
        Provided(
            Catalog,
            implementation="lending_tests.catalog.services.CatalogStandIn",
            principal_from=(),
        ),
    )
