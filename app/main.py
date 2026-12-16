from __future__ import annotations

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import ROOT
from app.crypto import encrypt_conn_url, public_error
from app.db import CleanJob, DataSource, Dataset, PrepRule, PrepRun, QueryJob, init_db, session
from app.engine import build_url, test_connection
from app.prep_service import KINDS, delete_rule, run_pipeline, run_rule, save_rule
from app.seed import seed_demo
from app.services import run_fetch, run_job, run_preview

app = FastAPI(title="数据清洗-demo")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
templates = Jinja2Templates(directory=str(ROOT / "app" / "templates"))


def _step_count(text: str) -> int:
    import json
    try:
        data = json.loads(text or "[]")
    except json.JSONDecodeError:
        return 0
    return len(data) if isinstance(data, list) else 0


templates.env.filters["step_count"] = _step_count


@app.on_event("startup")
def _startup() -> None:
    init_db()
    seed_demo()
    from app.schedule import start_scheduler
    start_scheduler()


def _q(request: Request) -> str:
    return "?embed=1" if request.query_params.get("embed") == "1" else ""


def _steps(db) -> dict:
    return {
        "sources_ready": db.query(DataSource).filter(DataSource.last_test_ok.is_(True)).count() > 0,
        "fetch_ready": db.query(Dataset).count() > 0,
        "jobs_ready": db.query(CleanJob).filter(CleanJob.status == "succeeded").count() > 0,
    }


def _ctx(request: Request, db, **extra):
    from app.clean_runtime import get_settings
    extra.setdefault("job_nav", "")
    extra.setdefault("clean_settings", get_settings(db))
    return {"request": request, "q": _q(request), "embed": bool(_q(request)), **_steps(db), **extra}


def _rules_from_form(drop_na: str, dedup: str, fill_cols: str, fill_value: str, filter_col: str, filter_value: str) -> list[dict]:
    rules = []
    if drop_na.strip():
        rules.append({"op": "drop_na", "cols": [part.strip() for part in drop_na.split(",") if part.strip()]})
    if dedup.strip():
        rules.append({"op": "dedup", "cols": [part.strip() for part in dedup.split(",") if part.strip()]})
    if fill_cols.strip():
        rules.append({"op": "fillna", "cols": [part.strip() for part in fill_cols.split(",") if part.strip()], "value": fill_value})
    if filter_col.strip():
        rules.append({"op": "filter_eq", "col": filter_col.strip(), "value": filter_value})
    return rules


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return RedirectResponse("/sources" + _q(request), status_code=302)


@app.get("/sources", response_class=HTMLResponse)
def sources_list(request: Request):
    db = session()
    try:
        rows = db.query(DataSource).order_by(DataSource.id.desc()).all()
        return templates.TemplateResponse(request, "sources.html", _ctx(request, db, sources=rows, active="sources"))
    finally:
        db.close()


@app.get("/sources/new", response_class=HTMLResponse)
def source_new(request: Request):
    db = session()
    try:
        return templates.TemplateResponse(request, "source_form.html", _ctx(request, db, source=None, error="", active="sources"))
    finally:
        db.close()


@app.post("/sources/new")
def source_create(
    request: Request,
    name: str = Form(...),
    db_type: str = Form(...),
    host: str = Form(""),
    port: str = Form(""),
    user: str = Form(""),
    password: str = Form(""),
    database: str = Form(""),
    description: str = Form(""),
):
    db = session()
    try:
        url = build_url(db_type, host, port, user, password, database)
        ok, message = test_connection(encrypt_conn_url(url))
        row = DataSource(
            name=name.strip(),
            db_type=db_type,
            conn_url_encrypted=encrypt_conn_url(url),
            description=description.strip(),
            last_test_ok=ok,
            last_test_message=message,
        )
        db.add(row)
        db.commit()
        return RedirectResponse("/sources" + _q(request), status_code=303)
    except Exception as exc:
        db.rollback()
        return templates.TemplateResponse(
            request,
            "source_form.html",
            _ctx(request, db, source=None, error=public_error(exc), active="sources"),
            status_code=400,
        )
    finally:
        db.close()


@app.post("/sources/{source_id}/test")
def source_test(source_id: int, request: Request):
    db = session()
    try:
        row = db.get(DataSource, source_id)
        if row is None:
            return RedirectResponse("/sources" + _q(request), status_code=303)
        ok, message = test_connection(row.conn_url_encrypted)
        row.last_test_ok = ok
        row.last_test_message = message
        db.commit()
        return RedirectResponse("/sources" + _q(request), status_code=303)
    finally:
        db.close()


@app.post("/sources/{source_id}/delete")
def source_delete(source_id: int, request: Request):
    db = session()
    try:
        row = db.get(DataSource, source_id)
        if row is not None:
            db.delete(row)
            db.commit()
        return RedirectResponse("/sources" + _q(request), status_code=303)
    finally:
        db.close()


@app.get("/fetch", response_class=HTMLResponse)
def fetch_page(request: Request):
    db = session()
    try:
        sources = db.query(DataSource).order_by(DataSource.name).all()
        datasets = db.query(Dataset).order_by(Dataset.id.desc()).limit(20).all()
        jobs = db.query(QueryJob).order_by(QueryJob.id.desc()).limit(20).all()
        return templates.TemplateResponse(
            request,
            "fetch.html",
            _ctx(request, db, sources=sources, datasets=datasets, jobs=jobs, error="", active="fetch"),
        )
    finally:
        db.close()


@app.post("/fetch/preview")
def fetch_preview(
    source_id: int = Form(...),
    sql: str = Form(""),
    table: str = Form(""),
    columns: str = Form(""),
):
    db = session()
    try:
        source = db.get(DataSource, int(source_id))
        if source is None:
            return JSONResponse({"ok": False, "error": "数据源不存在"}, status_code=404)
        payload = run_preview(source.conn_url_encrypted, source.db_type, sql, table or None, columns or None)
        return JSONResponse({"ok": True, **payload})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": public_error(exc)})
    finally:
        db.close()


@app.post("/fetch/run")
def fetch_run(request: Request, source_id: int = Form(...), sql: str = Form(...), dataset_name: str = Form("")):
    db = session()
    try:
        run_fetch(source_id, sql, dataset_name)
        return RedirectResponse("/fetch" + _q(request), status_code=303)
    except Exception as exc:
        sources = db.query(DataSource).order_by(DataSource.name).all()
        datasets = db.query(Dataset).order_by(Dataset.id.desc()).limit(20).all()
        jobs = db.query(QueryJob).order_by(QueryJob.id.desc()).limit(20).all()
        return templates.TemplateResponse(
            request,
            "fetch.html",
            _ctx(request, db, sources=sources, datasets=datasets, jobs=jobs, error=public_error(exc), active="fetch"),
            status_code=400,
        )
    finally:
        db.close()


@app.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    return RedirectResponse("/rules/source" + _q(request), status_code=302)


@app.post("/jobs/settings")
def jobs_settings(
    request: Request,
    fetch_batch_size: int = Form(10000),
    write_batch_size: int = Form(500),
    page_mode: str = Form("cursor"),
    keyset_column: str = Form("id"),
    mem_danger_ratio_pct: int = Form(90),
    parallel_shards: int = Form(1),
):
    from app.clean_runtime import save_settings
    db = session()
    try:
        save_settings(
            db,
            fetch_batch_size=fetch_batch_size,
            write_batch_size=write_batch_size,
            page_mode=page_mode,
            keyset_column=keyset_column,
            mem_danger_ratio_pct=mem_danger_ratio_pct,
            parallel_shards=parallel_shards,
        )
    finally:
        db.close()
    back = request.headers.get("referer") or ("/jobs/pipeline" + _q(request))
    return RedirectResponse(back, status_code=303)


@app.get("/rules/{kind}", response_class=HTMLResponse)
def rules_list(request: Request, kind: str):
    if kind not in KINDS:
        return RedirectResponse("/rules/source" + _q(request), status_code=302)
    db = session()
    try:
        rules = db.query(PrepRule).filter(PrepRule.kind == kind).order_by(PrepRule.id.desc()).all()
        datasets = db.query(Dataset).order_by(Dataset.id).all()
        sources = db.query(DataSource).order_by(DataSource.name).all()
        return templates.TemplateResponse(
            request,
            "rules.html",
            _ctx(
                request, db,
                kind=kind, kind_label=KINDS[kind], rules=rules, datasets=datasets, sources=sources,
                error="", active="jobs", job_nav=kind,
            ),
        )
    finally:
        db.close()


@app.get("/rules/{kind}/new", response_class=HTMLResponse)
def rules_new(request: Request, kind: str):
    if kind not in KINDS:
        return RedirectResponse("/rules/source" + _q(request), status_code=302)
    join = "&" if _q(request) else "?"
    return RedirectResponse(f"/rules/{kind}" + _q(request) + join + "open=1", status_code=302)


@app.post("/rules/{kind}/new")
def rules_create(
    request: Request,
    kind: str,
    name: str = Form(""),
    description: str = Form(""),
    definition: str = Form("[]"),
    schedule_enabled: str = Form(""),
    schedule_kind: str = Form(""),
    schedule_expr: str = Form(""),
    schedule_dataset_id: str = Form(""),
):
    db = session()
    try:
        save_rule(kind, name, definition, description, schedule_enabled, schedule_kind, schedule_expr, schedule_dataset_id)
        return RedirectResponse(f"/rules/{kind}" + _q(request), status_code=303)
    except Exception as exc:
        rules = db.query(PrepRule).filter(PrepRule.kind == kind).order_by(PrepRule.id.desc()).all()
        return templates.TemplateResponse(
            request, "rules.html",
            _ctx(
                request, db, kind=kind, kind_label=KINDS.get(kind, kind),
                rules=rules,
                datasets=db.query(Dataset).order_by(Dataset.id).all(),
                sources=db.query(DataSource).order_by(DataSource.name).all(),
                error=public_error(exc), open_modal=True, active="jobs", job_nav=kind,
            ),
            status_code=400,
        )
    finally:
        db.close()


@app.post("/rules/{rule_id}/delete")
def rules_delete(request: Request, rule_id: int):
    db = session()
    try:
        rule = db.get(PrepRule, rule_id)
        kind = rule.kind if rule else "source"
        delete_rule(rule_id)
        return RedirectResponse(f"/rules/{kind}" + _q(request), status_code=303)
    finally:
        db.close()


@app.post("/rules/{rule_id}/run")
def rules_run(
    request: Request,
    rule_id: int,
    dataset_id: int = Form(...),
    extra_dataset_id: str = Form(""),
    extra_alias: str = Form("extra"),
    target_source_id: str = Form(""),
    target_table: str = Form(""),
    write_mode: str = Form("upsert"),
    upsert_key: str = Form("id"),
):
    db = session()
    try:
        rule = db.get(PrepRule, rule_id)
        kind = rule.kind if rule else "source"
        run_rule(
            rule_id, dataset_id,
            int(extra_dataset_id) if extra_dataset_id else None,
            extra_alias, target_source_id, target_table, write_mode, upsert_key,
        )
        return RedirectResponse(f"/rules/{kind}" + _q(request), status_code=303)
    except Exception as exc:
        rule = db.get(PrepRule, rule_id)
        kind = rule.kind if rule else "source"
        rules = db.query(PrepRule).filter(PrepRule.kind == kind).order_by(PrepRule.id.desc()).all()
        datasets = db.query(Dataset).order_by(Dataset.id).all()
        sources = db.query(DataSource).order_by(DataSource.name).all()
        return templates.TemplateResponse(
            request, "rules.html",
            _ctx(
                request, db, kind=kind, kind_label=KINDS.get(kind, kind), rules=rules,
                datasets=datasets, sources=sources, error=public_error(exc), active="jobs", job_nav=kind,
            ),
            status_code=400,
        )
    finally:
        db.close()


@app.post("/jobs/run")
def jobs_run(
    request: Request,
    name: str = Form(""),
    dataset_id: int = Form(...),
    target_source_id: int = Form(...),
    target_table: str = Form(...),
    write_mode: str = Form("upsert"),
    upsert_key: str = Form("id"),
    drop_na: str = Form(""),
    dedup: str = Form(""),
    fill_cols: str = Form(""),
    fill_value: str = Form(""),
    filter_col: str = Form(""),
    filter_value: str = Form(""),
):
    db = session()
    try:
        rules = _rules_from_form(drop_na, dedup, fill_cols, fill_value, filter_col, filter_value)
        run_job(name, dataset_id, rules, target_source_id, target_table, write_mode, upsert_key)
        return RedirectResponse("/jobs" + _q(request), status_code=303)
    except Exception as exc:
        datasets = db.query(Dataset).order_by(Dataset.id).all()
        sources = db.query(DataSource).order_by(DataSource.name).all()
        jobs = db.query(CleanJob).order_by(CleanJob.id.desc()).limit(20).all()
        return templates.TemplateResponse(
            request,
            "jobs.html",
            _ctx(request, db, datasets=datasets, sources=sources, jobs=jobs, error=public_error(exc), active="jobs", job_nav="source"),
            status_code=400,
        )
    finally:
        db.close()


def _job_rows(db, status: str | None = None):
    query = db.query(CleanJob).order_by(CleanJob.id.desc())
    if status == "failed":
        query = query.filter(CleanJob.status == "failed")
    elif status == "active":
        query = query.filter(CleanJob.status.notin_(["succeeded", "failed"]))
    return query.limit(20).all()


def _prep_rows(db, status: str | None = None):
    query = db.query(PrepRun).order_by(PrepRun.id.desc())
    if status == "failed":
        query = query.filter(PrepRun.status == "failed")
    elif status == "active":
        query = query.filter(PrepRun.status.notin_(["succeeded", "failed"]))
    elif status == "pipeline":
        query = query.filter(PrepRun.kind == "pipeline")
    return query.limit(20).all()


@app.get("/jobs/pipeline", response_class=HTMLResponse)
def jobs_pipeline(request: Request):
    db = session()
    try:
        return templates.TemplateResponse(
            request,
            "pipeline.html",
            _ctx(
                request,
                db,
                runs=_prep_rows(db, "pipeline"),
                legacy=_job_rows(db),
                source_rules=db.query(PrepRule).filter(PrepRule.kind == "source").order_by(PrepRule.name).all(),
                agg_rules=db.query(PrepRule).filter(PrepRule.kind == "agg").order_by(PrepRule.name).all(),
                secondary_rules=db.query(PrepRule).filter(PrepRule.kind == "secondary").order_by(PrepRule.name).all(),
                construct_rules=db.query(PrepRule).filter(PrepRule.kind == "construct").order_by(PrepRule.name).all(),
                datasets=db.query(Dataset).order_by(Dataset.id).all(),
                sources=db.query(DataSource).order_by(DataSource.name).all(),
                error="",
                open_modal=False,
                active="jobs",
                job_nav="pipeline",
            ),
        )
    finally:
        db.close()


@app.post("/jobs/pipeline/run")
def jobs_pipeline_run(
    request: Request,
    name: str = Form(""),
    source_rule_id: int = Form(...),
    agg_rule_id: str = Form(""),
    secondary_rule_id: str = Form(""),
    construct_rule_id: str = Form(""),
    dataset_id: int = Form(...),
    extra_dataset_id: str = Form(""),
    extra_alias: str = Form("extra"),
    target_source_id: str = Form(""),
    target_table: str = Form(""),
    write_mode: str = Form("upsert"),
    upsert_key: str = Form("id"),
):
    db = session()
    try:
        run_pipeline(
            name, source_rule_id, agg_rule_id, secondary_rule_id, construct_rule_id,
            dataset_id, extra_dataset_id, extra_alias, target_source_id, target_table, write_mode, upsert_key,
        )
        return RedirectResponse("/jobs/pipeline" + _q(request), status_code=303)
    except Exception as exc:
        return templates.TemplateResponse(
            request,
            "pipeline.html",
            _ctx(
                request, db,
                runs=_prep_rows(db, "pipeline"),
                legacy=_job_rows(db),
                source_rules=db.query(PrepRule).filter(PrepRule.kind == "source").order_by(PrepRule.name).all(),
                agg_rules=db.query(PrepRule).filter(PrepRule.kind == "agg").order_by(PrepRule.name).all(),
                secondary_rules=db.query(PrepRule).filter(PrepRule.kind == "secondary").order_by(PrepRule.name).all(),
                construct_rules=db.query(PrepRule).filter(PrepRule.kind == "construct").order_by(PrepRule.name).all(),
                datasets=db.query(Dataset).order_by(Dataset.id).all(),
                sources=db.query(DataSource).order_by(DataSource.name).all(),
                error=public_error(exc),
                open_modal=True,
                active="jobs",
                job_nav="pipeline",
            ),
            status_code=400,
        )
    finally:
        db.close()


@app.get("/jobs/active", response_class=HTMLResponse)
def jobs_active(request: Request):
    kind = request.query_params.get("kind") or "all"
    db = session()
    try:
        runs = _prep_rows(db, "active")
        if kind != "all":
            runs = [item for item in runs if item.kind == kind]
        return templates.TemplateResponse(
            request, "runs.html",
            _ctx(request, db, runs=runs, kind_filter=kind, page_title="进行中",
                 lead="尚未结束的规则执行和清洗作业。本 demo 在页面里同步执行，提交后会直接进入成功或失败。",
                 empty="没有进行中的作业。", active="jobs", job_nav="active", status="active"),
        )
    finally:
        db.close()


@app.get("/jobs/failed", response_class=HTMLResponse)
def jobs_failed(request: Request):
    kind = request.query_params.get("kind") or "all"
    db = session()
    try:
        runs = _prep_rows(db, "failed")
        if kind != "all":
            runs = [item for item in runs if item.kind == kind]
        return templates.TemplateResponse(
            request, "runs.html",
            _ctx(request, db, runs=runs, kind_filter=kind, page_title="失败任务",
                 lead="执行失败的规则和清洗作业。先看错误，再改规则或数据后重新执行。",
                 empty="没有失败任务。", active="jobs", job_nav="failed", status="failed"),
        )
    finally:
        db.close()


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    db = session()
    try:
        return templates.TemplateResponse(request, "help.html", _ctx(request, db, active="help"))
    finally:
        db.close()


@app.get("/api/steps")
def api_steps():
    db = session()
    try:
        return _steps(db)
    finally:
        db.close()
