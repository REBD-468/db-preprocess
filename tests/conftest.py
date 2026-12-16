import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PREP_DATA", str(tmp_path))
    monkeypatch.setenv("DB_PREP_SEED", "0")
    from app import config, db

    config.DATA_DIR = tmp_path
    config.DB_PATH = tmp_path / "app.db"
    config.SECRET_PATH = tmp_path / "secret.key"
    config.SNAPSHOT_DIR = tmp_path / "snapshots"
    db.DATA_DIR = config.DATA_DIR
    db.DB_PATH = config.DB_PATH
    db.SNAPSHOT_DIR = config.SNAPSHOT_DIR
    db.init_db()
    from app import prep_service, services

    services.SNAPSHOT_DIR = config.SNAPSHOT_DIR
    prep_service.SNAPSHOT_DIR = config.SNAPSHOT_DIR
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
