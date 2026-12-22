"""Survey microdata acquisition and quality checks (discover, download, inventory, richness, verify, diagnose,
consolidate, prepare-collection). See :mod:`openfisca_data_manager.microdata.core`.

Browser cookie reading (the World Bank NADA catalog session) is deliberately excluded from this package; see
``core.COOKIE_FILE`` and the standalone ``wb-microdata-cookie`` script.
"""

from openfisca_data_manager.microdata.core import main

__all__ = ["main"]
