import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from os_acm.integration.permissions import _declared_permissions
from os_crm.model import Base
from tests.helpers import ALL_PERMS

CRM_ROOT = Path(__file__).resolve().parents[1]


def test_all_tables_and_indexes_are_crm_prefixed() -> None:
    for table in Base.metadata.tables.values():
        assert table.name.startswith("crm_"), table.name
        for index in table.indexes:
            assert str(index.name).startswith("crm_"), index.name


def test_permissions_declared() -> None:
    import os_crm.integration.acm_permissions  # noqa: F401

    declared = {name for name, _ in _declared_permissions}
    assert set(ALL_PERMS) <= declared
    assert all(name.startswith("crm.") for name in declared if name in ALL_PERMS)


def test_migration_uses_own_version_table_and_seeds(tmp_path) -> None:
    db_file = tmp_path / "crm.db"
    env = {
        **os.environ,
        "APP_ENV": "test",
        "CRM_DATABASE_URL": f"sqlite+aiosqlite:///{db_file.as_posix()}",
    }
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=CRM_ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
    with sqlite3.connect(db_file) as conn:
        tables = {row[0] for row in conn.execute("select name from sqlite_master where type='table'")}
        assert "alembic_version" not in tables
        assert "alembic_version_crm" in tables
        assert all(name.startswith("crm_") or name == "alembic_version_crm" for name in tables)
        responses = {
            row[0]
            for row in conn.execute("select code from crm_lookup_values where \"group\"='RESPONSE'")
        }
        assert "NOT RESPONCED" in responses
        products = dict(conn.execute("select name, allowed_units from crm_products"))
        assert set(products) == {"AAA", "BBB", "CCC"}
        assert json.loads(products["AAA"]) == ["NOS", "SET", "INCH", "INCHES"]
    subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "base"],
        cwd=CRM_ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
