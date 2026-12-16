from __future__ import annotations

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import ROOT
from app.crypto import encrypt_conn_url, public_error
from app.db import CleanJob, DataSource, Dataset, QueryJob, init_db, session
from app.engine import build_url, test_connection
from app.services import run_fetch, run_job, run_preview

app = FastAPI(title="数据库数据预处理")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
templates = Jinja2Templates(directory=str(ROOT / "app" / "templates"))


@app.on_event("startup")
def _startup() -> None:
    init_db()


def _q(request: Request) -> str:
    return "?embed=1" if request.query_params.get("embed") == "1" else ""


def _steps(db) -> dict:
    return {
        "sources_ready": db.query(DataSource).filter(DataSource.last_test_ok.is_(True)).count() > 0,
        "fetch_ready": db.query(Dataset).count() > 0,
        "jobs_ready": db.query(CleanJob).filter(CleanJob.status == "succeeded").count() > 0,
    }


def _ctx(request: Request, db, **extra):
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
    db = session()
    try:
        datasets = db.query(Dataset).order_by(Dataset.id.desc()).all()
        sources = db.query(DataSource).order_by(DataSource.name).all()
        jobs = db.query(CleanJob).order_by(CleanJob.id.desc()).limit(20).all()
        return templates.TemplateResponse(
            request,
            "jobs.html",
            _ctx(request, db, datasets=datasets, sources=sources, jobs=jobs, error="", active="jobs"),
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
        datasets = db.query(Dataset).order_by(Dataset.id.desc()).all()
        sources = db.query(DataSource).order_by(DataSource.name).all()
        jobs = db.query(CleanJob).order_by(CleanJob.id.desc()).limit(20).all()
        return templates.TemplateResponse(
            request,
            "jobs.html",
            _ctx(request, db, datasets=datasets, sources=sources, jobs=jobs, error=public_error(exc), active="jobs"),
            status_code=400,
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
