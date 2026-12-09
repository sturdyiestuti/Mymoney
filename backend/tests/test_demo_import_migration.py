"""Migration checks for isolated demos and statement-import deduplication."""

import importlib.util
from pathlib import Path

from sqlalchemy import Column

from backend.app.models import DemoWorkspace, Spending

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0006_demo_workspaces_and_import_deduplication.py"
)


class _OperationRecorder:
    def __init__(self):
        self.tables = {}
        self.indexes = []
        self.columns = []
        self.constraints = []
        self.dropped = []

    def create_table(self, name, *items, **kwargs):
        self.tables[name] = items

    def create_index(self, name, table_name, columns, **kwargs):
        self.indexes.append((name, table_name, list(columns), kwargs))

    def add_column(self, table_name, column):
        self.columns.append((table_name, column))

    def create_unique_constraint(self, name, table_name, columns):
        self.constraints.append((name, table_name, list(columns)))

    def drop_constraint(self, name, table_name, **kwargs):
        self.dropped.append(("constraint", name, table_name))

    def drop_column(self, table_name, column_name):
        self.dropped.append(("column", column_name, table_name))

    def drop_index(self, name, table_name=None):
        self.dropped.append(("index", name, table_name))

    def drop_table(self, table_name):
        self.dropped.append(("table", table_name, None))


def _migration():
    spec = importlib.util.spec_from_file_location(
        "mymoney_demo_import_migration",
        MIGRATION_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_demo_and_import_migration_matches_models():
    migration = _migration()
    recorder = _OperationRecorder()
    migration.op = recorder

    assert len(migration.revision) <= 32
    assert migration.down_revision == "0005_user_journal_entries"
    migration.upgrade()

    demo_columns = [
        item for item in recorder.tables["demo_workspaces"] if isinstance(item, Column)
    ]
    assert [column.name for column in demo_columns] == [
        column.name for column in DemoWorkspace.__table__.columns
    ]
    assert [index[0] for index in recorder.indexes] == [
        index.name for index in DemoWorkspace.__table__.indexes
    ]
    assert [(table, column.name) for table, column in recorder.columns] == [
        ("spending", "import_fingerprint")
    ]
    assert Spending.__table__.c.import_fingerprint.nullable is True
    assert recorder.constraints == [
        (
            "uq_spending_user_import_fingerprint",
            "spending",
            ["user_id", "import_fingerprint"],
        )
    ]

    migration.downgrade()
    assert len(recorder.dropped) == 4
