from __future__ import annotations

from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.crypto import decrypt_conn_url, public_error


def build_url(db_type: str, host: str, port: str, user: str, password: str, database: str) -> str:
    kind = (db_type or "").strip().lower()
    if kind == "sqlite":
        path = (database or host or "").strip()
        if not path:
            raise ValueError("请填写 SQLite 文件路径")
        return "sqlite:///" + path.replace("\\", "/")
    host = (host or "").strip()
    user = quote_plus((user or "").strip())
    password = quote_plus(password or "")
    database = (database or "").strip()
    if not host:
        raise ValueError("请填写主机")
    auth = user
    if password:
        auth = f"{user}:{password}"
    defaults = {"pg": "5432", "mysql": "3306", "oceanbase": "2881", "dm": "5236"}
    if kind not in defaults:
        raise ValueError("不支持的数据库类型")
    port = (port or "").strip() or defaults[kind]
    if kind == "pg":
        return f"postgresql+psycopg2://{auth}@{host}:{port}/{database}"
    if kind in {"mysql", "oceanbase"}:
        return f"mysql+pymysql://{auth}@{host}:{port}/{database}"
    return f"dm+dmPython://{auth}@{host}:{port}"


def make_engine(encrypted: str) -> Engine:
    url = decrypt_conn_url(encrypted)
    return create_engine(url, future=True, pool_pre_ping=True)


def test_connection(encrypted: str) -> tuple[bool, str]:
    engine = make_engine(encrypted)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "连接成功"
    except Exception as exc:
        return False, public_error(exc)
    finally:
        engine.dispose()
