from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import text

from app.config import PREVIEW_LIMIT, SNAPSHOT_DIR
from app.crypto import public_error
from app.db import CleanJob, Dataset, QueryJob
from app.engine import make_engine
from app.sqlguard import check_ident, fetch_sql, preview_sql, quote_ident, split_keys


def _records(df: pd.DataFrame) -> list[dict]:
    frame = df.head(PREVIEW_LIMIT).astype(object).where(df.head(PREVIEW_LIMIT).notna(), None)
    rows = frame.to_dict(orient="records")
    for row in rows:
        for key, value in list(row.items()):
            if hasattr(value, "isoformat"):
                row[key] = value.isoformat()
            elif not isinstance(value, (str, int, float, bool, type(None))):
                row[key] = str(value)
    return rows


def run_preview(encrypted: str, db_type: str, sql: str | None, table: str | None, columns: str | None) -> dict:
    if table:
        table_sql = quote_ident(table, db_type)
        cols = "*"
        if columns:
            parts = [quote_ident(part, db_type) for part in split_keys(columns)]
            cols = ", ".join(parts)
        statement = f"SELECT {cols} FROM {table_sql} LIMIT {PREVIEW_LIMIT}"
    else:
        statement = preview_sql(sql or "")
    engine = make_engine(encrypted)
    try:
        frame = pd.read_sql(text(statement), engine)
    finally:
        engine.dispose()
    return {"columns": list(frame.columns), "rows": _records(frame), "row_count": int(len(frame))}


def _db():
    from app.db import SessionLocal
    return SessionLocal()


def run_fetch(source_id: int, sql: str, dataset_name: str) -> QueryJob:
    from app.db import DataSource

    db = _db()
    try:
        source = db.get(DataSource, source_id)
        if source is None:
            raise ValueError("数据源不存在")
        statement = fetch_sql(sql)
        engine = make_engine(source.conn_url_encrypted)
        try:
            frame = pd.read_sql(text(statement), engine)
        finally:
            engine.dispose()
        name = (dataset_name or "").strip() or f"{source.name}-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        dataset = Dataset(
            name=name,
            source_id=source.id,
            sql=sql.strip(),
            row_count=int(len(frame)),
            columns_json=json.dumps(list(frame.columns), ensure_ascii=False),
        )
        db.add(dataset)
        db.flush()
        path = SNAPSHOT_DIR / f"{dataset.id}.csv"
        frame.to_csv(path, index=False)
        dataset.storage_path = str(path)
        job = QueryJob(
            source_id=source.id,
            dataset_id=dataset.id,
            sql=sql.strip(),
            status="succeeded",
            row_count=int(len(frame)),
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return job
    except Exception as exc:
        db.rollback()
        fail = QueryJob(source_id=source_id, sql=(sql or "").strip(), status="failed", error=public_error(exc))
        db.add(fail)
        db.commit()
        raise
    finally:
        db.close()


def _apply_rules(frame: pd.DataFrame, rules: list[dict]) -> pd.DataFrame:
    result = frame.copy()
    for rule in rules:
        op = (rule.get("op") or "").strip()
        cols = [check_ident(col) for col in rule.get("cols") or [] if str(col).strip()]
        if op == "drop_na":
            result = result.dropna(subset=cols or None)
        elif op == "dedup":
            result = result.drop_duplicates(subset=cols or None)
        elif op == "fillna":
            value = rule.get("value", "")
            targets = cols or list(result.columns)
            result[targets] = result[targets].fillna(value)
        elif op == "filter_eq":
            col = check_ident(rule.get("col") or "")
            result = result[result[col].astype(str) == str(rule.get("value", ""))]
        elif op:
            raise ValueError(f"不支持的清洗步骤：{op}")
    return result


def _write_back(encrypted: str, db_type: str, table: str, frame: pd.DataFrame, mode: str, upsert_key: str) -> int:
    table_name = quote_ident(table, db_type)
    engine = make_engine(encrypted)
    try:
        if mode == "replace":
            frame.to_sql(check_ident(table), engine, if_exists="replace", index=False)
            return int(len(frame))
        if mode == "append":
            frame.to_sql(check_ident(table), engine, if_exists="append", index=False)
            return int(len(frame))
        keys = split_keys(upsert_key)
        missing = [key for key in keys if key not in frame.columns]
        if missing:
            raise ValueError("结果中没有 Upsert 键列：" + ", ".join(missing))
        columns = [check_ident(col) for col in frame.columns]
        quoted_cols = [quote_ident(col, db_type) for col in columns]
        placeholders = ", ".join(f":{col}" for col in columns)
        assignments = ", ".join(
            f"{quote_ident(col, db_type)} = :{col}" for col in columns if col not in keys
        )
        where = " AND ".join(f"{quote_ident(key, db_type)} = :{key}" for key in keys)
        insert_sql = text(
            f"INSERT INTO {table_name} ({', '.join(quoted_cols)}) VALUES ({placeholders})"
        )
        update_sql = text(f"UPDATE {table_name} SET {assignments} WHERE {where}") if assignments else None
        exists_sql = text(f"SELECT 1 FROM {table_name} WHERE {where} LIMIT 1")
        written = 0
        with engine.begin() as conn:
            for record in frame.to_dict(orient="records"):
                params = {col: None if pd.isna(record[col]) else record[col] for col in columns}
                found = conn.execute(exists_sql, params).first()
                if found and update_sql is not None:
                    conn.execute(update_sql, params)
                elif not found:
                    conn.execute(insert_sql, params)
                written += 1
        return written
    finally:
        engine.dispose()


def run_job(
    name: str,
    dataset_id: int,
    rules: list[dict],
    target_source_id: int,
    target_table: str,
    write_mode: str,
    upsert_key: str,
) -> CleanJob:
    from app.db import DataSource

    mode = write_mode if write_mode in {"upsert", "append", "replace"} else "upsert"
    db = _db()
    job = CleanJob(
        name=name.strip() or "数据作业",
        dataset_id=dataset_id,
        rule_json=json.dumps(rules, ensure_ascii=False),
        target_source_id=target_source_id,
        target_table=check_ident(target_table),
        write_mode=mode,
        upsert_key=upsert_key.strip() or "id",
        status="failed",
    )
    try:
        dataset = db.get(Dataset, dataset_id)
        source = db.get(DataSource, target_source_id)
        if dataset is None or not dataset.storage_path:
            raise ValueError("取数结果不存在")
        if source is None:
            raise ValueError("目标数据源不存在")
        frame = pd.read_csv(dataset.storage_path)
        frame = _apply_rules(frame, rules)
        count = _write_back(
            source.conn_url_encrypted,
            source.db_type,
            job.target_table,
            frame,
            mode,
            job.upsert_key,
        )
        job.status = "succeeded"
        job.row_count = count
        job.error = ""
        db.add(job)
        db.commit()
        db.refresh(job)
        return job
    except Exception as exc:
        job.error = public_error(exc)
        db.add(job)
        db.commit()
        raise
    finally:
        db.close()
