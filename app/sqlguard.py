from __future__ import annotations

import re

from app.config import FETCH_MAX_ROWS, PREVIEW_LIMIT

_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.S)
_COMMENT_LINE = re.compile(r"--[^\n]*")
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|merge|"
    r"call|exec|execute|attach|detach|pragma|copy|into|replace)\b",
    re.I,
)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def assert_readonly(sql: str) -> str:
    statement = (sql or "").strip().rstrip(";").strip()
    if not statement:
        raise ValueError("请输入 SQL")
    if ";" in statement:
        raise ValueError("只允许一条 SQL")
    cleaned = _COMMENT_BLOCK.sub(" ", statement)
    cleaned = _COMMENT_LINE.sub(" ", cleaned).strip()
    if _FORBIDDEN.search(cleaned):
        raise ValueError("只允许只读查询，不能修改数据")
    head = cleaned.lstrip().lower()
    if not (head.startswith("select") or head.startswith("with")):
        raise ValueError("只允许 SELECT 或 WITH")
    return statement


def preview_sql(sql: str, limit: int = PREVIEW_LIMIT) -> str:
    inner = assert_readonly(sql)
    cap = max(1, min(int(limit), PREVIEW_LIMIT))
    return f"SELECT * FROM ({inner}) AS _preview LIMIT {cap}"


def fetch_sql(sql: str) -> str:
    inner = assert_readonly(sql)
    return f"SELECT * FROM ({inner}) AS _fetch LIMIT {FETCH_MAX_ROWS}"


def check_ident(name: str) -> str:
    text = (name or "").strip()
    if not _IDENT.match(text):
        raise ValueError(f"非法标识符：{name}")
    return text


def quote_ident(name: str, db_type: str) -> str:
    ident = check_ident(name)
    if db_type in {"mysql", "oceanbase"}:
        return f"`{ident}`"
    return f'"{ident}"'


def split_keys(raw: str) -> list[str]:
    keys = [check_ident(part) for part in (raw or "").split(",") if part.strip()]
    if not keys:
        raise ValueError("请填写 Upsert 键列")
    return keys
