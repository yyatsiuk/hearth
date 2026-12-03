"""The package version has one source: `hearth.__version__`."""

from importlib import metadata

import hearth


def test_installed_metadata_version_matches_module_version() -> None:
    assert metadata.version("hearth-reader") == hearth.__version__
