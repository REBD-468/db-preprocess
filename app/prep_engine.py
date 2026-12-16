"""源表清洗、二次清洗、多表聚合、特征构造。算子与原平台预处理引擎一致。"""
from __future__ import annotations

import re
from typing import NamedTuple

import pandas as pd

_EVAL_BUILTINS = {"abs", "round"}
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FILTER_STR_MATCHES = frozenset({"equals", "startswith", "endswith", "contains", "regex"})
_AGG_FUNCS = {"sum", "mean", "count", "min", "max", "nunique", "first", "last", "median", "std"}
_AGG_OPS = {"join", "groupby_agg", "py_script"}
_CONSTRUCT_OPS = {"date_diff", "arith", "fill_zero", "time_window"}

CLEAN_OPS = (
    "drop_na", "dedup", "filter_range", "filter_isin", "filter_str", "filter_compare",
    "drop_cols", "rename_cols", "cast_type", "fill_na", "calc_formula", "date_diff", "py_script",
)


class ApplyResult(NamedTuple):
    df: pd.DataFrame
    log: list[str]


def apply_rules(df: pd.DataFrame, rule_def: list[dict]) -> ApplyResult:
    skip_log: list[str] = []
    work = df.copy()
    for i, step in enumerate(rule_def or [], start=1):
        op = step.get("op", "")
        skipped, reason = _check_missing_cols(work, op, step)
        if skipped:
            skip_log.append(f"步骤{i}({op}): {reason}，已跳过")
            continue
        try:
            work = _apply_clean(work, op, step)
            skip_log.append(f"步骤{i}({op}): ok")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"清洗步骤{i} op={op!r} 执行失败: {exc}") from exc
    return ApplyResult(work, skip_log)


def _check_missing_cols(df: pd.DataFrame, op: str, step: dict) -> tuple[bool, str]:
    existing = set(df.columns)
    if op in ("drop_na", "dedup", "drop_cols"):
        cols = [c for c in (step.get("cols") or []) if c]
        missing = [c for c in cols if c not in existing]
        if missing:
            return True, f"列 {missing} 不存在"
    elif op in ("filter_range", "cast_type", "fill_na", "filter_isin", "filter_compare", "filter_str"):
        col = step.get("col", "")
        if not col:
            return True, "未指定列名 col"
        if col not in existing:
            return True, f"列 {col!r} 不存在"
    elif op == "rename_cols":
        missing = [c for c in (step.get("mapping") or {}) if c not in existing]
        if missing:
            return True, f"列 {missing} 不存在"
    elif op == "calc_formula":
        formula = step.get("formula", "")
        new_col = step.get("new_col") or step.get("col", "")
        if not new_col or not formula:
            return True, "未指定 new_col 或 formula"
        missing = [c for c in set(_IDENT_RE.findall(formula)) if c not in existing and c not in _EVAL_BUILTINS]
        if missing:
            return True, f"公式引用列 {missing} 不存在"
    elif op == "date_diff":
        start, end, new_col = step.get("col_start", ""), step.get("col_end", ""), step.get("new_col", "")
        if not (start and end and new_col):
            return True, "未指定 col_start / col_end / new_col"
        missing = [c for c in (start, end) if c not in existing]
        if missing:
            return True, f"列 {missing} 不存在"
    return False, ""


def _apply_clean(df: pd.DataFrame, op: str, step: dict) -> pd.DataFrame:
    if op == "drop_na":
        cols = step.get("cols") or None
        return df.dropna(subset=cols)
    if op == "dedup":
        cols = step.get("cols") or None
        keep = step.get("keep", "first")
        return df.drop_duplicates(subset=cols, keep=keep if keep != "none" else False)
    if op == "filter_range":
        col = step["col"]
        mask = pd.Series(True, index=df.index)
        if step.get("min") not in (None, ""):
            mask &= pd.to_numeric(df[col], errors="coerce") >= float(step["min"])
        if step.get("max") not in (None, ""):
            mask &= pd.to_numeric(df[col], errors="coerce") <= float(step["max"])
        return df[mask]
    if op == "drop_cols":
        return df.drop(columns=step.get("cols") or [])
    if op == "rename_cols":
        return df.rename(columns=step.get("mapping") or {})
    if op == "cast_type":
        col, dtype = step["col"], step["dtype"]
        if dtype == "datetime":
            df[col] = pd.to_datetime(df[col], errors="coerce")
        else:
            df[col] = df[col].astype(dtype, errors="ignore")
        return df
    if op == "fill_na":
        df[step["col"]] = df[step["col"]].fillna(step.get("value", ""))
        return df
    if op == "calc_formula":
        new_col = step.get("new_col") or step.get("col")
        df[new_col] = df.eval(step.get("formula", ""), engine="python")
        return df
    if op == "filter_isin":
        values = step.get("values") or []
        if not values:
            raise ValueError("filter_isin 缺少 values")
        if df[step["col"]].dtype == object:
            mask = df[step["col"]].astype(str).isin([str(v) for v in values])
        else:
            mask = df[step["col"]].isin(values)
        if step.get("negate"):
            mask = ~mask
        return df[mask]
    if op == "filter_str":
        return _apply_filter_str(df, step)
    if op == "filter_compare":
        return _apply_filter_compare(df, step)
    if op == "date_diff":
        unit = step.get("unit", "days")
        divisor = {"days": 86400.0, "hours": 3600.0, "minutes": 60.0, "seconds": 1.0}.get(unit)
        if divisor is None:
            raise ValueError(f"date_diff 不支持的单位 {unit!r}")
        start = pd.to_datetime(df[step["col_start"]], errors="coerce")
        end = pd.to_datetime(df[step["col_end"]], errors="coerce")
        df[step["new_col"]] = (end - start).dt.total_seconds() / divisor
        return df
    if op == "py_script":
        return _py_script(step.get("code", ""), df, multi=False)
    raise ValueError(f"未知清洗操作: {op!r}")


def _apply_filter_compare(df: pd.DataFrame, step: dict) -> pd.DataFrame:
    col, cmp, value = step.get("col", ""), step.get("cmp", "=="), step.get("value")
    if cmp in ("==", "!="):
        if df[col].dtype == object:
            series, target = df[col].astype(str), str(value)
        else:
            series, target = df[col], value
        mask = series == target if cmp == "==" else series != target
    elif cmp in (">", ">=", "<", "<="):
        num = pd.to_numeric(df[col], errors="coerce")
        target = float(value)
        mask = {">": num > target, ">=": num >= target, "<": num < target, "<=": num <= target}[cmp]
    else:
        raise ValueError(f"filter_compare 不支持的比较符 {cmp!r}")
    return df[mask]


def _apply_filter_str(df: pd.DataFrame, step: dict) -> pd.DataFrame:
    col = step.get("col", "")
    match = (step.get("match") or "contains").strip().lower()
    if match not in _FILTER_STR_MATCHES:
        raise ValueError(f"filter_str 不支持的 match={match!r}")
    values = [str(v) for v in (step.get("values") or []) if str(v) != ""]
    if not values:
        raise ValueError("filter_str 缺少 values")
    series = df[col].astype(str).mask(df[col].isna(), "")
    if step.get("strip", True):
        series = series.str.strip()
    if step.get("ignore_case") and match != "regex":
        series = series.str.lower()
        values = [v.lower() for v in values]
    masks = []
    for pattern in values:
        if match == "equals":
            masks.append(series == pattern)
        elif match == "startswith":
            masks.append(series.str.startswith(pattern, na=False))
        elif match == "endswith":
            masks.append(series.str.endswith(pattern, na=False))
        elif match == "contains":
            masks.append(series.str.contains(pattern, case=True, regex=False, na=False))
        else:
            masks.append(series.str.contains(re.compile(pattern), na=False))
    mask = masks[0]
    for item in masks[1:]:
        mask = mask & item if step.get("logic") == "all" else mask | item
    if step.get("negate"):
        mask = ~mask
    return df[mask]


def _py_script(code: str, data, *, multi: bool) -> pd.DataFrame:
    if not (code or "").strip():
        raise ValueError("py_script 缺少脚本内容 code")
    ns: dict = {"pd": pd}
    try:
        exec(code, ns)  # noqa: S102 — 与原平台一致：脚本须定义 transform
    except Exception as exc:
        raise ValueError(f"py_script 脚本加载失败: {exc}") from exc
    fn = ns.get("transform")
    if not callable(fn):
        raise ValueError("py_script 脚本须定义函数 transform")
    try:
        result = fn(data)
    except Exception as exc:
        raise ValueError(f"py_script transform() 执行失败: {exc}") from exc
    if not isinstance(result, pd.DataFrame):
        raise ValueError("py_script transform() 须返回 DataFrame")
    return result


def apply_agg(dfs: dict[str, pd.DataFrame], agg_def: list[dict]) -> ApplyResult:
    log: list[str] = []
    last = None
    tables = dict(dfs)
    for i, step in enumerate(agg_def or [], start=1):
        op = step.get("op", "")
        try:
            last = _apply_agg_one(tables, op, step) or last
            log.append(f"步骤{i}({op}): ok")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"聚合步骤{i} op={op!r} 执行失败: {exc}") from exc
    if last and last in tables:
        return ApplyResult(tables[last], log)
    if tables:
        return ApplyResult(next(iter(tables.values())), log)
    raise ValueError("聚合结果为空")


def _need(dfs: dict, alias: str, op: str) -> pd.DataFrame:
    if alias not in dfs:
        raise ValueError(f"{op} 引用的表别名 {alias!r} 不存在（可用：{list(dfs)}）")
    return dfs[alias]


def _resolve_cols(df: pd.DataFrame, wanted, *, table_alias: str, role: str) -> list:
    names = wanted if isinstance(wanted, list) else [c.strip() for c in str(wanted or "").split(",") if c.strip()]
    if not names:
        raise ValueError(f"{role} 为空")
    lookup = {str(c).strip().upper(): c for c in df.columns}
    resolved, missing = [], []
    for raw in names:
        hit = lookup.get(str(raw).strip().upper())
        (resolved if hit is not None else missing).append(hit if hit is not None else str(raw))
    if missing:
        raise ValueError(f"表 {table_alias!r} 缺少{role}列 {missing}")
    return resolved


def _apply_agg_one(dfs: dict[str, pd.DataFrame], op: str, step: dict) -> str | None:
    if op == "join":
        left_a, right_a = step.get("left", ""), step.get("right", "")
        if not left_a or not right_a:
            raise ValueError("join 缺少 left / right 别名")
        how = step.get("how", "inner")
        if how not in ("inner", "left", "right", "outer"):
            raise ValueError(f"join 不支持的 how={how!r}")
        left, right = _need(dfs, left_a, "join"), _need(dfs, right_a, "join")
        if step.get("on"):
            keys = _resolve_cols(left, step["on"], table_alias=left_a, role="连接")
            keys_r = _resolve_cols(right, step["on"], table_alias=right_a, role="连接")
            right = right.rename(columns={kr: kl for kl, kr in zip(keys, keys_r) if kl != kr})
            merged = left.merge(right, how=how, on=keys, suffixes=("", "_r"))
        elif step.get("left_on") and step.get("right_on"):
            lk = _resolve_cols(left, step["left_on"], table_alias=left_a, role="left_on")
            rk = _resolve_cols(right, step["right_on"], table_alias=right_a, role="right_on")
            merged = left.merge(right, how=how, left_on=lk, right_on=rk, suffixes=("", "_r"))
        else:
            raise ValueError("join 需指定 on 或 left_on + right_on")
        into = step.get("into") or left_a
        dfs[into] = merged
        return into
    if op == "groupby_agg":
        src = step.get("src") or (next(iter(dfs)) if len(dfs) == 1 else "")
        if not src:
            raise ValueError("groupby_agg 缺少 src 别名")
        df = _need(dfs, src, "groupby_agg")
        by_cols = _resolve_cols(df, step.get("by"), table_alias=src, role="分组")
        aggs = step.get("aggs") or []
        if not aggs:
            raise ValueError("groupby_agg 缺少 aggs")
        named = {}
        for item in aggs:
            func = item.get("func")
            if func not in _AGG_FUNCS:
                raise ValueError(f"groupby_agg 不支持的聚合函数 {func!r}")
            col = _resolve_cols(df, item.get("col"), table_alias=src, role="聚合")[0]
            named[item.get("as") or f"{col}_{func}"] = (col, func)
        into = step.get("into") or "_result"
        dfs[into] = df.groupby(by_cols, as_index=False).agg(**named)
        return into
    if op == "py_script":
        result = _py_script(step.get("code", ""), dfs, multi=True)
        into = step.get("into") or "_result"
        dfs[into] = result
        return into
    raise ValueError(f"未知聚合操作: {op!r}")


def apply_construct(dfs: dict[str, pd.DataFrame], construct_def: list[dict]) -> ApplyResult:
    log: list[str] = []
    last = None
    tables = dict(dfs)
    for i, step in enumerate(construct_def or [], start=1):
        op = step.get("op", "")
        try:
            if op in _AGG_OPS:
                last = _apply_agg_one(tables, op, step) or last
            else:
                last = _apply_construct_one(tables, op, step) or last
            log.append(f"步骤{i}({op}): ok")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"构造步骤{i} op={op!r} 执行失败: {exc}") from exc
    if last and last in tables:
        return ApplyResult(tables[last], log)
    if tables:
        return ApplyResult(next(iter(tables.values())), log)
    raise ValueError("构造结果为空")


def _default_src(dfs: dict, op: str) -> str:
    if len(dfs) == 1:
        return next(iter(dfs))
    raise ValueError(f"{op} 缺少 src 别名")


def _apply_construct_one(dfs: dict[str, pd.DataFrame], op: str, step: dict) -> str | None:
    if op == "date_diff":
        src = step.get("src") or _default_src(dfs, op)
        df = _need(dfs, src, op).copy()
        c0 = _resolve_cols(df, step.get("col_start"), table_alias=src, role="开始")[0]
        c1 = _resolve_cols(df, step.get("col_end"), table_alias=src, role="结束")[0]
        unit = step.get("unit") or "days"
        divisor = {"days": 86400.0, "hours": 3600.0, "minutes": 60.0, "seconds": 1.0}.get(unit, 86400.0)
        start = pd.to_datetime(df[c0], errors="coerce")
        end = pd.to_datetime(df[c1], errors="coerce")
        df[step.get("new_col") or "date_diff"] = (end - start).dt.total_seconds() / divisor
        into = step.get("into") or src
        dfs[into] = df
        return into
    if op == "arith":
        src = step.get("src") or _default_src(dfs, op)
        df = _need(dfs, src, op).copy()
        new_col, formula = step.get("new_col"), (step.get("formula") or "").strip()
        if not new_col or not formula:
            raise ValueError("arith 需 new_col 与 formula")
        df[new_col] = df.eval(formula)
        into = step.get("into") or src
        dfs[into] = df
        return into
    if op == "fill_zero":
        src = step.get("src") or _default_src(dfs, op)
        df = _need(dfs, src, op).copy()
        cols = step.get("cols") or []
        if isinstance(cols, str):
            cols = [c.strip() for c in cols.split(",") if c.strip()]
        if not cols:
            raise ValueError("fill_zero 需 cols")
        for col in cols:
            if col not in df.columns:
                raise ValueError(f"fill_zero 列 {col!r} 不存在")
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        into = step.get("into") or src
        dfs[into] = df
        return into
    if op == "time_window":
        src = step.get("src") or _default_src(dfs, op)
        df = _need(dfs, src, op).copy()
        date_col, value_col = step.get("date_col"), step.get("value_col")
        by = step.get("by")
        months = int(step.get("months") or 6)
        func = step.get("agg") or step.get("func") or "sum"
        as_name = step.get("as") or f"{value_col}_{months}m"
        by_cols = by if isinstance(by, list) else [c.strip() for c in str(by or "").split(",") if c.strip()]
        if not date_col or not value_col or not by_cols:
            raise ValueError("time_window 需 date_col / value_col / by")
        if func not in ("sum", "mean", "count", "min", "max"):
            raise ValueError(f"time_window 不支持的 agg={func!r}")
        dts = pd.to_datetime(df[date_col], errors="coerce")
        cutoff = pd.Timestamp.now() - pd.DateOffset(months=months)
        work = df.loc[dts >= cutoff].copy()
        work["_v"] = pd.to_numeric(work[value_col], errors="coerce").fillna(0)
        into = step.get("into") or "_result"
        if work.empty:
            dfs[into] = pd.DataFrame(columns=by_cols + [as_name])
        else:
            grouped = work.groupby(by_cols, as_index=False)["_v"].agg(func)
            dfs[into] = grouped.rename(columns={"_v": as_name})
        return into
    raise ValueError(f"未知构造操作: {op!r}")
