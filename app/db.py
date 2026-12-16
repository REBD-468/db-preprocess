from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.config import DATA_DIR, DB_PATH, SNAPSHOT_DIR


class Base(DeclarativeBase):
    pass


class DataSource(Base):
    __tablename__ = "data_source"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    db_type: Mapped[str] = mapped_column(String(32))
    conn_url_encrypted: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    last_test_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    last_test_message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Dataset(Base):
    __tablename__ = "dataset"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    source_id: Mapped[int] = mapped_column(ForeignKey("data_source.id"))
    sql: Mapped[str] = mapped_column(Text)
    storage_path: Mapped[str] = mapped_column(Text, default="")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    columns_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class QueryJob(Base):
    __tablename__ = "query_job"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("data_source.id"))
    dataset_id: Mapped[int | None] = mapped_column(ForeignKey("dataset.id"), nullable=True)
    sql: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="succeeded")
    error: Mapped[str] = mapped_column(Text, default="")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class PrepRule(Base):
    __tablename__ = "prep_rule"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(200))
    definition: Mapped[str] = mapped_column(Text, default="[]")
    description: Mapped[str] = mapped_column(Text, default="")
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    schedule_kind: Mapped[str] = mapped_column(String(16), default="")
    schedule_expr: Mapped[str] = mapped_column(String(128), default="")
    schedule_dataset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule_last_fired: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class PrepRun(Base):
    __tablename__ = "prep_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("prep_rule.id"), nullable=True)
    source_rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agg_rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    secondary_rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    construct_rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dataset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra_dataset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra_alias: Mapped[str] = mapped_column(String(64), default="extra")
    target_source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_table: Mapped[str] = mapped_column(String(200), default="")
    write_mode: Mapped[str] = mapped_column(String(16), default="")
    upsert_key: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(16), default="succeeded")
    error: Mapped[str] = mapped_column(Text, default="")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    log: Mapped[str] = mapped_column(Text, default="")
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    processed_rows: Mapped[int] = mapped_column(Integer, default=0)
    total_steps: Mapped[int] = mapped_column(Integer, default=0)
    current_step: Mapped[int] = mapped_column(Integer, default=0)
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    schedule_kind: Mapped[str] = mapped_column(String(16), default="")
    schedule_expr: Mapped[str] = mapped_column(String(128), default="")
    schedule_last_fired: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class CleanSettings(Base):
    __tablename__ = "clean_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    fetch_batch_size: Mapped[int] = mapped_column(Integer, default=10000)
    write_batch_size: Mapped[int] = mapped_column(Integer, default=500)
    page_mode: Mapped[str] = mapped_column(String(16), default="cursor")
    keyset_column: Mapped[str] = mapped_column(String(64), default="id")
    mem_danger_ratio_pct: Mapped[int] = mapped_column(Integer, default=90)
    parallel_shards: Mapped[int] = mapped_column(Integer, default=1)


class CleanJob(Base):
    __tablename__ = "clean_job"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    dataset_id: Mapped[int] = mapped_column(ForeignKey("dataset.id"))
    rule_json: Mapped[str] = mapped_column(Text, default="[]")
    target_source_id: Mapped[int] = mapped_column(ForeignKey("data_source.id"))
    target_table: Mapped[str] = mapped_column(String(200))
    write_mode: Mapped[str] = mapped_column(String(16), default="upsert")
    upsert_key: Mapped[str] = mapped_column(String(200), default="id")
    status: Mapped[str] = mapped_column(String(16), default="succeeded")
    error: Mapped[str] = mapped_column(Text, default="")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def _engine():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    return create_engine(
        f"sqlite:///{DB_PATH}",
        future=True,
        connect_args={"check_same_thread": False},
    )


engine = _engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_db() -> None:
    global engine, SessionLocal
    engine = _engine()
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    Base.metadata.create_all(engine)
    _ensure_columns()


def _ensure_columns() -> None:
    present = inspect(engine)
    wanted = {
        "prep_rule": {
            "schedule_enabled": "BOOLEAN DEFAULT 0",
            "schedule_kind": "VARCHAR(16) DEFAULT ''",
            "schedule_expr": "VARCHAR(128) DEFAULT ''",
            "schedule_dataset_id": "INTEGER",
            "schedule_last_fired": "DATETIME",
        },
        "prep_run": {
            "total_rows": "INTEGER DEFAULT 0",
            "processed_rows": "INTEGER DEFAULT 0",
            "total_steps": "INTEGER DEFAULT 0",
            "current_step": "INTEGER DEFAULT 0",
            "schedule_enabled": "BOOLEAN DEFAULT 0",
            "schedule_kind": "VARCHAR(16) DEFAULT ''",
            "schedule_expr": "VARCHAR(128) DEFAULT ''",
            "schedule_last_fired": "DATETIME",
        },
    }
    for table, columns in wanted.items():
        if table not in present.get_table_names():
            continue
        have = {col["name"] for col in present.get_columns(table)}
        for name, ddl in columns.items():
            if name in have:
                continue
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def session() -> Session:
    return SessionLocal()
