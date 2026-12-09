"""Model and additive-migration consistency checks for finance tables."""

import importlib.util
from pathlib import Path

from sqlalchemy import Column, ForeignKeyConstraint
from sqlalchemy.dialects import postgresql

from backend.app.models import Base

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0003_user_finance.py"
)
FINANCE_TABLES = {
    "people",
    "people_ledger_entries",
    "spending",
    "received",
}


class _OperationRecorder:
    def __init__(self):
        self.tables = {}
        self.indexes = []
        self.dropped = []

    def create_table(self, name, *items, **kwargs):
        self.tables[name] = items

    def create_index(self, name, table_name, columns, **kwargs):
        self.indexes.append((name, table_name, columns, kwargs))

    def drop_index(self, name, table_name=None):
        self.dropped.append(("index", name, table_name))

    def drop_table(self, name):
        self.dropped.append(("table", name, None))


def _migration():
    spec = importlib.util.spec_from_file_location(
        "mymoney_user_finance_migration",
        MIGRATION_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _type_signature(column_type):
    signature = {"type": type(column_type).__name__}
    for attribute in ("length", "timezone", "as_uuid"):
        if hasattr(column_type, attribute):
            signature[attribute] = getattr(column_type, attribute)
    return tuple(sorted(signature.items()))


def _default_signature(column):
    if column.server_default is None:
        return None
    value = column.server_default.arg
    return value.text if hasattr(value, "text") else str(value)


def _foreign_key_signatures(items):
    signatures = []
    for item in items:
        if isinstance(item, Column):
            signatures.extend(
                ((item.name,), (foreign_key.target_fullname,), (foreign_key.ondelete or "").upper())
                for foreign_key in item.foreign_keys
            )
        elif isinstance(item, ForeignKeyConstraint):
            signatures.append((
                tuple(item.column_keys),
                tuple(element.target_fullname for element in item.elements),
                (item.ondelete or "").upper(),
            ))
    return sorted(signatures)


def _index_columns(columns):
    expressions = []
    for column in columns:
        if isinstance(column, str):
            expressions.append(column)
        else:
            compiled = column.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
            normalized = " ".join(str(compiled).lower().split())
            for table_name in FINANCE_TABLES:
                normalized = normalized.replace(f"{table_name}.", "")
            expressions.append(normalized)
    return expressions


def test_finance_migration_is_additive_and_matches_model_columns_and_indexes():
    migration = _migration()
    recorder = _OperationRecorder()
    migration.op = recorder

    assert migration.down_revision == "0002_auth_rate_limit_events"
    migration.upgrade()
    assert set(recorder.tables) == FINANCE_TABLES
    assert FINANCE_TABLES <= set(Base.metadata.tables)

    migration_indexes = {
        name: (table_name, columns, kwargs)
        for name, table_name, columns, kwargs in recorder.indexes
    }
    model_indexes = {
        index.name: index
        for table_name in FINANCE_TABLES
        for index in Base.metadata.tables[table_name].indexes
    }
    assert set(migration_indexes) == set(model_indexes)

    for table_name in FINANCE_TABLES:
        model_table = Base.metadata.tables[table_name]
        migration_columns = [
            item for item in recorder.tables[table_name] if isinstance(item, Column)
        ]
        model_columns = [
            column
            for column in model_table.columns
            if not (table_name == "spending" and column.name == "import_fingerprint")
        ]
        assert [column.name for column in migration_columns] == [
            column.name for column in model_columns
        ]
        for model_column, migration_column in zip(
            model_columns,
            migration_columns,
            strict=True,
        ):
            assert _type_signature(model_column.type) == _type_signature(
                migration_column.type
            )
            assert model_column.nullable is migration_column.nullable
            assert model_column.primary_key is migration_column.primary_key
            assert _default_signature(model_column) == _default_signature(
                migration_column
            )

        assert _foreign_key_signatures(model_table.constraints) == (
            _foreign_key_signatures(recorder.tables[table_name])
        )

    for name, index in model_indexes.items():
        table_name, columns, kwargs = migration_indexes[name]
        assert table_name == index.table.name
        assert bool(kwargs.get("unique", False)) is index.unique
        assert _index_columns(columns) == _index_columns(index.expressions)

    migration.downgrade()
    assert len(recorder.dropped) == len(model_indexes) + len(FINANCE_TABLES)
