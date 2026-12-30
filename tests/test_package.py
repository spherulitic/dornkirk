from importlib.metadata import version

import dornkirk


def test_distribution_version_matches_package() -> None:
    assert version("dornkirk") == dornkirk.__version__
