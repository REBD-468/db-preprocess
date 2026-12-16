"""保存并执行各级预处理规则，以及把它们串成清洗作业。"""
from __future__ import annotations

import json

import pandas as pd

from app.config import SNAPSHOT_DIR
from app.crypto import public_error
from app.db import DataSource, Dataset, PrepRule, PrepRun
from app.clean_runtime import (
    apply_chunkable,
    get_settings,
    iter_chunks,
    memory_note,
    rules_allow_chunk,
    schema_error,
)
from app.prep_engine import apply_agg, apply_construct, apply_rules
from app.services import _write_back


KINDS = {
    "source": "源表清洗",
    "secondary": "二次清洗",
    "agg": "多表聚合",
    "construct": "特征构造",
}


def _db():
    from app.db import SessionLocal
    return SessionLocal()


def loads(text: str) -> list:
    try:
        data = json.loads(text or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError("规则步骤不是合法 JSON") from exc
    if not isinstance(data, list) or not data:
        raise ValueError("至少添加一个步骤")
    return data


def save_rule(
    kind: str,
    name: str,
    definition: str,
    description: str,
    schedule_enabled: str = "",
    schedule_kind: str = "",
    schedule_expr: str = "",
    schedule_dataset_id: str = "",
) -> PrepRule:
    if kind not in KINDS:
        raise ValueError("未知规则类型")
    steps = loads(definition)
    db = _db()
    try:
        rule = PrepRule(
            kind=kind,
            name=(name or "").strip() or KINDS[kind],
            definition=json.dumps(steps, ensure_ascii=False),
            description=(description or "").strip(),
            schedule_enabled=schedule_enabled in {"1", "true", "on"},
            schedule_kind=schedule_kind if schedule_kind in {"interval", "cron"} else "",
            schedule_expr=(schedule_expr or "").strip(),
            schedule_dataset_id=int(schedule_dataset_id) if str(schedule_dataset_id).strip() else None,
        )
        db.add(rule)
        db.commit()
        db.refresh(rule)
        return rule
    finally:
        db.close()


def delete_rule(rule_id: int) -> None:
    db = _db()
    try:
        rule = db.get(PrepRule, rule_id)
        if rule is not None:
            db.delete(rule)
            db.commit()
    finally:
        db.close()


def _frame(db, dataset_id: int) -> tuple[Dataset, pd.DataFrame]:
    dataset = db.get(Dataset, dataset_id)
    if dataset is None or not dataset.storage_path:
        raise ValueError("取数结果不存在")
    return dataset, pd.read_csv(dataset.storage_path)


def _store_result(db, source_id: int, name: str, frame: pd.DataFrame, sql: str) -> Dataset:
    dataset = Dataset(
        name=name,
        source_id=source_id,
        sql=sql,
        row_count=int(len(frame)),
        columns_json=json.dumps(list(frame.columns), ensure_ascii=False),
    )
    db.add(dataset)
    db.flush()
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SNAPSHOT_DIR / f"{dataset.id}.csv"
    frame.to_csv(path, index=False)
    dataset.storage_path = str(path)
    return dataset


def _maybe_write(db, frame: pd.DataFrame, source_id: str, table: str, mode: str, upsert_key: str) -> str:
    if not source_id or not (table or "").strip():
        return ""
    source = db.get(DataSource, int(source_id))
    if source is None:
        raise ValueError("目标数据源不存在")
    mode = mode if mode in {"upsert", "append", "replace"} else "upsert"
    checked = schema_error(source.conn_url_encrypted, table.strip(), list(frame.columns))
    if checked == "MISSING_TABLE" and mode in {"replace", "append"}:
        checked = None
    if checked:
        raise ValueError(checked)
    settings = get_settings(db)
    step = max(1, int(settings.write_batch_size or 500))
    count = 0
    for offset in range(0, len(frame), step):
        part = frame.iloc[offset:offset + step]
        part_mode = "append" if mode == "replace" and offset else mode
        count += _write_back(
            source.conn_url_encrypted,
            source.db_type,
            table.strip(),
            part,
            part_mode,
            upsert_key or "id",
        )
    return f"写回 {table} {count} 行，写批 {step}"


def run_rule(
    rule_id: int,
    dataset_id: int,
    extra_dataset_id: int | None,
    extra_alias: str,
    target_source_id: str,
    target_table: str,
    write_mode: str,
    upsert_key: str,
) -> PrepRun:
    db = _db()
    run = PrepRun(kind="source", rule_id=rule_id, dataset_id=dataset_id, status="failed")
    try:
        rule = db.get(PrepRule, rule_id)
        if rule is None:
            raise ValueError("规则不存在")
        steps = json.loads(rule.definition or "[]")
        primary, frame = _frame(db, dataset_id)
        settings = get_settings(db)
        notes = [memory_note(settings.fetch_batch_size, write_mode or "upsert", settings.mem_danger_ratio_pct)]
        run.kind = rule.kind
        run.name = rule.name
        run.status = "running"
        run.total_steps = len(steps)
        db.add(run)
        db.commit()
        if rule.kind in {"source", "secondary"} and rules_allow_chunk(steps):
            origin = db.get(DataSource, primary.source_id)
            pieces = []
            processed = 0
            chunks = 0
            for piece in iter_chunks(
                primary,
                settings,
                origin.conn_url_encrypted if origin else None,
                origin.db_type if origin else None,
            ):
                chunks += 1
                pieces.append(apply_chunkable(piece, steps, settings.parallel_shards))
                processed += len(piece)
                run.processed_rows = processed
                run.total_rows = processed
                run.current_step = len(steps)
                db.commit()
            out = pd.concat(pieces, ignore_index=True) if pieces else frame.iloc[0:0]
            notes.append(f"分块 {chunks} 片，每片最多 {settings.fetch_batch_size} 行，分页 {settings.page_mode}")
            if settings.parallel_shards > 1:
                notes.append(f"并行 {settings.parallel_shards} 路")
        elif rule.kind in {"source", "secondary"}:
            result = apply_rules(frame, steps)
            out = result.df
            notes.extend(result.log)
        else:
            alias = (extra_alias or "extra").strip() or "extra"
            tables = {"main": frame}
            if extra_dataset_id:
                _, extra = _frame(db, int(extra_dataset_id))
                tables[alias] = extra
            result = apply_agg(tables, steps) if rule.kind == "agg" else apply_construct(tables, steps)
            out = result.df
            notes.extend(result.log)
        _store_result(db, primary.source_id, f"{rule.name}结果", out, primary.sql)
        write_note = _maybe_write(db, out, target_source_id, target_table, write_mode, upsert_key)
        if write_note:
            notes.append(write_note)
        run.kind = rule.kind
        run.name = rule.name
        run.extra_dataset_id = extra_dataset_id
        run.extra_alias = extra_alias or "extra"
        run.target_source_id = int(target_source_id) if target_source_id else None
        run.target_table = target_table or ""
        run.write_mode = write_mode or ""
        run.upsert_key = upsert_key or ""
        run.status = "succeeded"
        run.row_count = int(len(out))
        run.log = "\n".join(notes)
        run.error = ""
        db.add(run)
        db.commit()
        db.refresh(run)
        return run
    except Exception as exc:
        run.error = public_error(exc)
        db.add(run)
        db.commit()
        raise
    finally:
        db.close()


def run_pipeline(
    name: str,
    source_rule_id: int,
    agg_rule_id: str,
    secondary_rule_id: str,
    construct_rule_id: str,
    dataset_id: int,
    extra_dataset_id: str,
    extra_alias: str,
    target_source_id: str,
    target_table: str,
    write_mode: str,
    upsert_key: str,
) -> PrepRun:
    db = _db()
    run = PrepRun(
        kind="pipeline",
        name=(name or "").strip() or "清洗作业",
        source_rule_id=source_rule_id,
        dataset_id=dataset_id,
        status="failed",
    )
    try:
        source_rule = db.get(PrepRule, source_rule_id)
        if source_rule is None or source_rule.kind != "source":
            raise ValueError("请选择源表清洗规则")
        primary, frame = _frame(db, dataset_id)
        settings = get_settings(db)
        notes = [memory_note(settings.fetch_batch_size, write_mode or "upsert", settings.mem_danger_ratio_pct)]
        cleaned = apply_rules(frame, json.loads(source_rule.definition or "[]"))
        frame = cleaned.df
        notes.extend(cleaned.log)
        if rules_allow_chunk(json.loads(source_rule.definition or "[]")):
            notes.append(f"源表规则可分块；当前作业含后续阶段时按整表衔接，读批 {settings.fetch_batch_size}")
        tables = {"main": frame}
        alias = (extra_alias or "extra").strip() or "extra"
        if extra_dataset_id:
            _, extra = _frame(db, int(extra_dataset_id))
            tables[alias] = extra

        def _optional(raw: str, kind: str):
            if not raw:
                return None
            rule = db.get(PrepRule, int(raw))
            if rule is None or rule.kind != kind:
                raise ValueError(f"所选{KINDS[kind]}规则不存在")
            return rule

        agg_rule = _optional(agg_rule_id, "agg")
        secondary = _optional(secondary_rule_id, "secondary")
        construct = _optional(construct_rule_id, "construct")
        if agg_rule is not None:
            aggregated = apply_agg(tables, json.loads(agg_rule.definition or "[]"))
            frame = aggregated.df
            notes.extend(aggregated.log)
            tables = {"main": frame, **({alias: tables[alias]} if alias in tables else {})}
        if secondary is not None:
            second = apply_rules(frame, json.loads(secondary.definition or "[]"))
            frame, notes = second.df, notes + second.log
            tables["main"] = frame
        if construct is not None:
            built = apply_construct({"main": frame}, json.loads(construct.definition or "[]"))
            frame = built.df
            notes.extend(built.log)
        _store_result(db, primary.source_id, f"{run.name}结果", frame, primary.sql)
        write_note = _maybe_write(db, frame, target_source_id, target_table, write_mode, upsert_key)
        if write_note:
            notes.append(write_note)
        run.agg_rule_id = agg_rule.id if agg_rule else None
        run.secondary_rule_id = secondary.id if secondary else None
        run.construct_rule_id = construct.id if construct else None
        run.extra_dataset_id = int(extra_dataset_id) if extra_dataset_id else None
        run.extra_alias = alias
        run.target_source_id = int(target_source_id) if target_source_id else None
        run.target_table = target_table or ""
        run.write_mode = write_mode or ""
        run.upsert_key = upsert_key or ""
        run.status = "succeeded"
        run.row_count = int(len(frame))
        run.log = "\n".join(notes)
        run.error = ""
        db.add(run)
        db.commit()
        db.refresh(run)
        return run
    except Exception as exc:
        run.error = public_error(exc)
        db.add(run)
        db.commit()
        raise
    finally:
        db.close()
