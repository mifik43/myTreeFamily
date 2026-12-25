"""The offline migration must use the current app factory, without running it on import."""
import runpy
from unittest.mock import patch

from models import db


def test_legacy_dates_script_import_is_safe():
    with patch("app.create_app", side_effect=AssertionError("Unexpected database initialization")) as factory:
        namespace = runpy.run_module("migrate_dates", run_name="migration_import_test")
        factory.assert_not_called()
        assert namespace["db"] is db
        assert namespace["create_app"] is factory
        assert callable(namespace["migrate"])
