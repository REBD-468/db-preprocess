import os
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PREP_DATA", str(tmp_path))
    from app import config, db

    config.DATA_DIR = tmp_path
    config.DB_PATH = tmp_path / "app.db"
    config.SECRET_PATH = tmp_path / "secret.key"
    config.SNAPSHOT_DIR = tmp_path / "snapshots"
    db.init_db()
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


def test_chain_preview_fetch_upsert(client, tmp_path: Path):
    source = tmp_path / "biz.sqlite"
    frame = pd.DataFrame({"id": [1, 2], "name": ["a", None]})
    frame.to_sql("orders", f"sqlite:///{source.as_posix()}", index=False)

    created = client.post(
        "/sources/new",
        data={
            "name": "本地库",
            "db_type": "sqlite",
            "database": str(source),
            "description": "测试",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303

    preview = client.post("/fetch/preview", data={"source_id": 1, "sql": "SELECT id, name FROM orders"})
    body = preview.json()
    assert body["ok"] is True
    assert body["row_count"] == 2
    assert "id" in body["columns"]

    rejected = client.post("/fetch/preview", data={"source_id": 1, "sql": "DELETE FROM orders"})
    assert rejected.json()["ok"] is False

    fetched = client.post(
        "/fetch/run",
        data={"source_id": 1, "sql": "SELECT id, name FROM orders", "dataset_name": "订单"},
        follow_redirects=False,
    )
    assert fetched.status_code == 303

    keys = client.post("/fetch/preview", data={"source_id": 1, "table": "orders", "columns": "id"})
    assert keys.json()["ok"] is True
    assert keys.json()["columns"] == ["id"]

    import sqlite3

    with sqlite3.connect(source) as conn:
        conn.execute("UPDATE orders SET name='changed' WHERE id=1")

    job = client.post(
        "/jobs/run",
        data={
            "name": "去掉空名称",
            "dataset_id": 1,
            "target_source_id": 1,
            "target_table": "orders",
            "write_mode": "upsert",
            "upsert_key": "id",
            "drop_na": "name",
        },
        follow_redirects=False,
    )
    assert job.status_code == 303
    left = pd.read_sql("SELECT id, name FROM orders ORDER BY id", f"sqlite:///{source.as_posix()}")
    assert list(left["id"]) == [1, 2]
    assert left.iloc[0]["name"] == "a"
    assert pd.isna(left.iloc[1]["name"])

    steps = client.get("/api/steps").json()
    assert steps == {"sources_ready": True, "fetch_ready": True, "jobs_ready": True}

    page = client.get("/sources?embed=1")
    assert "数据源设置" in page.text
    assert "已连通" in page.text
