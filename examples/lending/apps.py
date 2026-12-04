"""The lending app's declaration."""

from catalog.contracts import Catalog
from neolith import NeolithAppConfig


class LendingConfig(NeolithAppConfig):
    """Lending calls ``catalog.v1``, in this process or over HTTP, whichever
    the host it runs in provides.
    """

    name = "lending"
    label = "lending"
    requires = (Catalog,)
