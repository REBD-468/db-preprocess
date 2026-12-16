"""按规则上的间隔或 cron 再次执行。"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

_started = False


def start_scheduler() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True).start()


def _loop() -> None:
    import time
    while True:
        try:
            tick()
        except Exception:
            pass
        time.sleep(30)


def _due(kind: str, expr: str, last, now: datetime) -> bool:
    if kind == "interval":
        try:
            minutes = max(1, int(expr))
        except ValueError:
            return False
        if last is None:
            return True
        return (now - last).total_seconds() >= minutes * 60
    parts = (expr or "").split()
    if len(parts) < 2:
        return False
    minute, hour = parts[0], parts[1]
    if minute not in {"*", str(now.minute)} and not _step(minute, now.minute):
        return False
    if hour not in {"*", str(now.hour)}:
        return False
    if last is not None and last.strftime("%Y%m%d%H%M") == now.strftime("%Y%m%d%H%M"):
        return False
    return True


def _step(token: str, value: int) -> bool:
    if not token.startswith("*/"):
        return False
    try:
        step = int(token[2:])
    except ValueError:
        return False
    return step > 0 and value % step == 0


def tick() -> None:
    from app.db import PrepRule, session
    from app.prep_service import run_rule

    db = session()
    now = datetime.now(timezone.utc)
    try:
        rules = db.query(PrepRule).filter(PrepRule.schedule_enabled.is_(True)).all()
        due = []
        for rule in rules:
            if not rule.schedule_dataset_id:
                continue
            anchor = rule.schedule_last_fired or rule.created_at
            if _due(rule.schedule_kind, rule.schedule_expr, anchor, now):
                due.append((rule.id, rule.schedule_dataset_id))
                rule.schedule_last_fired = now
        db.commit()
    finally:
        db.close()
    for rule_id, dataset_id in due:
        try:
            run_rule(rule_id, dataset_id, None, "extra", "", "", "upsert", "id")
        except Exception:
            pass
