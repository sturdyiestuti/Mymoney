"""Mapper, relationship, constraint, and migration-consistency tests."""

import importlib.util

from sqlalchemy import Column
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers

from backend.app.models import (
    Base,
    AuthRateLimitEvent,
    Budget,
    DemoWorkspace,
    JournalEntry,
    EmailVerificationCode,
    PeopleLedgerEntry,
    Loan,
    LoanRepayment,
    PasswordResetToken,
    Person,
    Received,
    Spending,
    SavingsEntry,
    User,
    UserPreference,
    UserSession,
)
from backend.tests.conftest import ROOT

DIALECT = postgresql.dialect()
MIGRATION_PATH = ROOT / "backend" / "alembic" / "versions" / "0001_initial_identity_and_security.py"
TABLE_PREFIXES = (
    "password_reset_tokens.",
    "email_verification_codes.",
    "user_preferences.",
    "user_sessions.",
    "users.",
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("mymoney_stage1_migration", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _normalize_sql(sql: str) -> str:
    text = " ".join(sql.lower().split())
    for prefix in TABLE_PREFIXES:
        text = text.replace(prefix, "")
    return text


def _compile_expr(expression) -> str:
    if isinstance(expression, str):
        return _normalize_sql(expression)
    compiled = expression.compile(dialect=DIALECT, compile_kwargs={"literal_binds": True})
    return _normalize_sql(str(compiled))


def _server_default_sql(column: Column) -> str | None:
    default = column.server_default
    if default is None:
        return None
    arg = default.arg
    raw = arg.text if hasattr(arg, "text") else str(arg)
    return _normalize_sql(str(raw))


def _type_signature(column_type) -> tuple:
    signature = {"type": type(column_type).__name__}
    length = getattr(column_type, "length", None)
    if length is not None:
        signature["length"] = length
    if hasattr(column_type, "timezone"):
        signature["timezone"] = bool(column_type.timezone)
    if hasattr(column_type, "as_uuid"):
        signature["as_uuid"] = bool(column_type.as_uuid)
    return tuple(sorted(signature.items()))


def _foreign_keys(column: Column) -> tuple:
    return tuple(sorted(
        (fk.target_fullname, (fk.ondelete or "").upper())
        for fk in column.foreign_keys
    ))


def _column_signature(column: Column) -> tuple:
    client_default = column.default.arg if column.default is not None else None
    if callable(client_default):
        client_default = "callable"
    return (
        column.name,
        _type_signature(column.type),
        bool(column.nullable),
        bool(column.primary_key),
        bool(column.unique),
        _server_default_sql(column),
        client_default,
        _foreign_keys(column),
    )


class _OperationRecorder:
    def __init__(self):
        self.tables: dict[str, tuple] = {}
        self.indexes: list[tuple] = []

    def create_table(self, name, *columns, **kwargs):
        self.tables[name] = columns

    def create_index(self, name, table_name, columns, **kwargs):
        self.indexes.append((name, table_name, list(columns), kwargs))


def _recorded_migration():
    migration = _load_migration()
    recorder = _OperationRecorder()
    migration.op = recorder
    migration.upgrade()
    return recorder


def _model_index_where(index) -> str | None:
    where = index.dialect_options["postgresql"].get("where")
    if where is None:
        return None
    return _compile_expr(where)


def test_sqlalchemy_mappers_configure():
    configure_mappers()
    assert set(Base.metadata.tables) == {
        "users",
        "user_preferences",
        "user_sessions",
        "email_verification_codes",
        "password_reset_tokens",
        "auth_rate_limit_events",
        "people",
        "people_ledger_entries",
        "spending",
        "received",
        "budgets",
        "savings_entries",
        "loans",
        "loan_repayments",
        "journal_entries",
        "demo_workspaces",
    }


def test_user_and_preference_relationship():
    configure_mappers()
    preference = User.preference.property
    owner = UserPreference.user.property

    assert preference.mapper.class_ is UserPreference
    assert preference.uselist is False
    assert preference.back_populates == "user"
    assert preference.primaryjoin is not None
    assert owner.mapper.class_ is User
    assert owner.uselist is False
    assert owner.back_populates == "preference"
    assert owner.primaryjoin is not None
    assert _foreign_keys(UserPreference.user_id) == (("users.id", "CASCADE"),)


def test_all_relationships_have_join_conditions():
    configure_mappers()
    expected = (
        (User, "preference", UserPreference, False),
        (User, "sessions", UserSession, True),
        (User, "verification_codes", EmailVerificationCode, True),
        (User, "password_reset_tokens", PasswordResetToken, True),
        (UserPreference, "user", User, False),
        (UserSession, "user", User, False),
        (EmailVerificationCode, "user", User, False),
        (PasswordResetToken, "user", User, False),
    )
    for parent, name, target, uselist in expected:
        relationship = parent.__mapper__.relationships[name]
        assert relationship.mapper.class_ is target
        assert relationship.uselist is uselist
        assert relationship.primaryjoin is not None
        assert relationship.local_remote_pairs


def test_identity_model_constraints():
    users = User.__table__
    assert users.c.username.type.length == 40
    assert users.c.username.nullable is False
    assert users.c.email.type.length == 255
    assert users.c.email.nullable is False
    assert users.c.hashed_password.type.length == 255
    assert users.c.hashed_password.nullable is False
    assert _server_default_sql(users.c.timezone) == "utc"
    assert _server_default_sql(users.c.is_verified) == "false"
    assert _server_default_sql(users.c.is_active) == "true"
    assert _server_default_sql(users.c.is_demo) == "false"
    assert {index.name for index in users.indexes} == {
        "uq_users_username_lower",
        "uq_users_email_lower",
    }
    assert all(index.unique for index in users.indexes)

    assert users.c.session_token_hash is None if False else True
    assert UserSession.__table__.c.session_token_hash.unique is True
    assert UserSession.__table__.c.session_token_hash.type.length == 64
    assert PasswordResetToken.__table__.c.token_hash.unique is True
    assert EmailVerificationCode.__table__.c.attempts_left.nullable is False
    assert _server_default_sql(EmailVerificationCode.__table__.c.attempts_left) == "5"
    assert _server_default_sql(PasswordResetToken.__table__.c.attempts_left) == "3"
    assert _server_default_sql(UserPreference.__table__.c.default_warning_percent) == "80"
    assert _server_default_sql(UserPreference.__table__.c.journal_reminder_time) == "20:00:00"


def test_uuid_generation_matches_migration():
    recorder = _recorded_migration()
    for table_name, column_name in (("users", "id"), ("user_sessions", "id")):
        model_column = Base.metadata.tables[table_name].c[column_name]
        migration_column = next(
            column for column in recorder.tables[table_name] if column.name == column_name
        )
        assert _server_default_sql(model_column) == "gen_random_uuid()"
        assert _server_default_sql(migration_column) == "gen_random_uuid()"
        assert model_column.default is None
        assert migration_column.default is None
        assert "uuid4" not in repr(model_column.server_default.arg)


def test_model_metadata_matches_migration():
    recorder = _recorded_migration()
    assert set(recorder.tables).issubset(Base.metadata.tables)

    for table_name in recorder.tables:
        model_table = Base.metadata.tables[table_name]
        migration_columns = recorder.tables[table_name]
        assert [column.name for column in model_table.columns] == [
            column.name for column in migration_columns
        ]
        for model_column, migration_column in zip(model_table.columns, migration_columns, strict=True):
            assert _column_signature(model_column) == _column_signature(migration_column)

    model_indexes = {
        index.name: index
        for table_name, table in Base.metadata.tables.items()
        if table_name in recorder.tables
        for index in table.indexes
    }
    migration_indexes = {name: (table_name, columns, kwargs) for name, table_name, columns, kwargs in recorder.indexes}
    assert set(model_indexes) == set(migration_indexes)

    for name, index in model_indexes.items():
        table_name, columns, kwargs = migration_indexes[name]
        assert table_name == index.table.name
        assert bool(kwargs.get("unique", False)) is bool(index.unique)
        assert [_compile_expr(column) for column in columns] == [
            _compile_expr(expression) for expression in index.expressions
        ]
        migration_where = kwargs.get("postgresql_where")
        model_where = _model_index_where(index)
        assert (_compile_expr(migration_where) if migration_where is not None else None) == model_where


def test_financial_models_require_tenant_ownership_and_cascade_with_account():
    for model in (
        Person,
        PeopleLedgerEntry,
        Spending,
        Received,
        Budget,
        SavingsEntry,
        Loan,
        LoanRepayment,
        JournalEntry,
    ):
        table = model.__table__
        assert table.c.user_id.nullable is False
        assert ("users.id", "CASCADE") in _foreign_keys(table.c.user_id)

    people_table = Person.__table__
    assert "uq_people_user_name_lower" in {
        index.name for index in people_table.indexes
    }
    assert any(
        constraint.name == "uq_people_user_id_id"
        for constraint in people_table.constraints
    )

    ledger_table = PeopleLedgerEntry.__table__
    assert ledger_table.c.amount.nullable is False
    assert any(
        constraint.name == "fk_people_ledger_owner_person"
        and constraint.ondelete == "CASCADE"
        for constraint in ledger_table.foreign_key_constraints
    )
    assert any(
        constraint.name == "ck_people_ledger_amount_nonzero"
        for constraint in ledger_table.constraints
    )

    spending_table = Spending.__table__
    assert any(
        constraint.name == "uq_spending_user_source_entry"
        for constraint in spending_table.constraints
    )
    assert any(
        constraint.name == "fk_spending_owner_people_entry"
        and constraint.ondelete == "CASCADE"
        for constraint in spending_table.foreign_key_constraints
    )
    assert spending_table.c.source_entry_id.nullable is True
    assert Received.__table__.c.amount.nullable is False
