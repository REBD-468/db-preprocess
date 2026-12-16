"""分块读写、结构检查、内存预检和清洗设置。"""
from __future__ import annotations

import ctypes
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from sqlalchemy import inspect, text

from app.crypto import decrypt_conn_url
from app.db import CleanSettings
from app.engine import make_engine
from app.prep_engine import apply_rules
from app.sqlguard import assert_readonly, quote_ident

_CHUNK_OPS = {
    "drop_na", "filter_range", "filter_isin", "filter_str", "filter_compare",
    "drop_cols", "rename_cols", "cast_type", "fill_na", "calc_formula", "date_diff",
}
_FULL_TOKENS = ("groupby", ".merge(", "drop_duplicates", "pivot", "concat(")


def rules_allow_chunk(steps: list[dict]) -> bool:
    if not steps:
        return True
    for step in steps:
        op = (step.get("op") or "").strip()
        if op in _CHUNK_OPS:
            continue
        if op == "py_script":
            if step.get("needs_full_df") or step.get("chunkable") is False:
                return False
            if step.get("chunkable") is True:
                continue
            code = (step.get("code") or "").lower()
            if any(token in code for token in _FULL_TOKENS):
                return False
            continue
        return False
    return True


def get_settings(db) -> CleanSettings:
    row = db.get(CleanSettings, 1)
    if row is None:
        row = CleanSettings(id=1)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def save_settings(db, **fields) -> CleanSettings:
    row = get_settings(db)
    row.fetch_batch_size = _clamp(fields.get("fetch_batch_size"), 1, 2_000_000, 10000)
    row.write_batch_size = _clamp(fields.get("write_batch_size"), 1, 50_000, 500)
    mode = (fields.get("page_mode") or "cursor").strip()
    row.page_mode = mode if mode in {"cursor", "keyset"} else "cursor"
    row.keyset_column = (fields.get("keyset_column") or "id").strip() or "id"
    row.mem_danger_ratio_pct = _clamp(fields.get("mem_danger_ratio_pct"), 50, 99, 90)
    row.parallel_shards = _clamp(fields.get("parallel_shards"), 1, 4, 1)
    db.commit()
    db.refresh(row)
    return row


def _py_scalar(value):
    """SQL 参数需要 Python 标量。numpy.int64 绑到 SQLite 后比较会变成空结果。"""
    item = getattr(value, "item", None)
    if item is None or isinstance(value, (str, bytes)):
        return value
    try:
        return item()
    except Exception:
        return value


def _clamp(raw, low: int, high: int, default: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return min(high, max(low, value))


def available_mb() -> float:
    class Status(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = Status()
    status.dwLength = ctypes.sizeof(Status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.ullAvailPhys / (1024 * 1024)


def memory_note(batch: int, write_mode: str, danger_pct: int) -> str:
    peak = 350.0 + max(1, batch) * 0.18
    if (write_mode or "upsert") == "upsert":
        peak *= 1.15
    avail = available_mb()
    line = avail * danger_pct / 100.0
    text_note = f"[预检] 分批峰值约 {peak:.0f} MB，可用内存 {avail:.0f} MB，危险线 {danger_pct}%"
    if peak > line:
        text_note += "，已超过危险线，仍按分片执行"
    return text_note


def schema_error(encrypted: str, table: str, columns: list[str]) -> str | None:
    if not table or not columns:
        return None
    url = decrypt_conn_url(encrypted)
    engine = make_engine(encrypted)
    try:
        names = [col["name"] for col in inspect(engine).get_columns(table)]
    except Exception as exc:
        missing = str(exc).lower()
        if "no such table" in missing or "does not exist" in missing or type(exc).__name__ == "NoSuchTableError":
            return "MISSING_TABLE"
        return f"洗前 schema 校验失败：无法读取目标表结构（{exc}）"
    finally:
        engine.dispose()
    have = {name.lower() for name in names}
    missing = [col for col in columns if col.lower() not in have]
    if not missing:
        return None
    shown = "、".join(missing[:30])
    return f"洗前 schema 校验失败：目标表缺少字段 {shown}"


def iter_chunks(dataset, settings: CleanSettings, encrypted: str | None, db_type: str | None):
    batch = max(1, int(settings.fetch_batch_size or 10000))
    sql = (dataset.sql or "").strip()
    if encrypted and sql:
        try:
            assert_readonly(sql)
            yield from _iter_sql(encrypted, db_type or "sqlite", sql, settings)
            return
        except Exception:
            pass
    if dataset.storage_path:
        for frame in pd.read_csv(dataset.storage_path, chunksize=batch):
            yield frame
        return
    raise ValueError("没有可分批读取的数据")


def _iter_sql(encrypted: str, db_type: str, sql: str, settings: CleanSettings):
    batch = max(1, int(settings.fetch_batch_size or 10000))
    engine = make_engine(encrypted)
    key = quote_ident(settings.keyset_column or "id", db_type)
    try:
        if settings.page_mode == "keyset":
            last = None
            while True:
                if last is None:
                    statement = f"SELECT * FROM ({sql}) AS _chunk ORDER BY {key} LIMIT {batch}"
                    params = {}
                else:
                    statement = (
                        f"SELECT * FROM ({sql}) AS _chunk WHERE {key} > :last "
                        f"ORDER BY {key} LIMIT {batch}"
                    )
                    params = {"last": last}
                with engine.connect() as conn:
                    result = conn.execute(text(statement), params)
                    rows = result.fetchall()
                    columns = list(result.keys())
                if not rows:
                    break
                frame = pd.DataFrame(rows, columns=columns)
                yield frame
                last = _py_scalar(frame.iloc[-1][settings.keyset_column])
                if len(frame) < batch:
                    break
            return
        with engine.connect() as conn:
            result = conn.execution_options(stream_results=True).execute(text(sql))
            columns = list(result.keys())
            while True:
                rows = result.fetchmany(batch)
                if not rows:
                    break
                yield pd.DataFrame(rows, columns=columns)
    finally:
        engine.dispose()


def apply_chunkable(frame: pd.DataFrame, steps: list[dict], shards: int) -> pd.DataFrame:
    if shards <= 1 or len(frame) < shards * 2:
        return apply_rules(frame, steps).df
    size = max(1, len(frame) // shards)
    parts = [frame.iloc[i:i + size] for i in range(0, len(frame), size)]
    with ThreadPoolExecutor(max_workers=min(shards, len(parts))) as pool:
        outs = list(pool.map(lambda part: apply_rules(part, steps).df, parts))
    return pd.concat(outs, ignore_index=True)
