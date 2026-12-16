"""首次启动时放入一张示例订单库，以及几条已经跑过的清洗作业。"""
from __future__ import annotations

import json
import os
import sqlite3

import pandas as pd

from app.config import DATA_DIR, SNAPSHOT_DIR
from app.crypto import encrypt_conn_url
from app.db import CleanJob, DataSource, Dataset, PrepRule, QueryJob, session


EXAMPLE_NAME = "示例订单库"
EXAMPLE_SQL = "SELECT id, customer, status, amount FROM orders"


def _example_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "id": [1, 2, 3, 4, 5],
            "customer": ["张三", None, "李四", "张三", "王五"],
            "status": ["paid", "paid", "unpaid", "paid", "paid"],
            "amount": [20.0, 15.0, 8.0, 20.0, None],
        }
    )


def _ensure_sqlite(path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        frame = _example_frame()
        frame.to_sql("orders", "sqlite:///" + path.as_posix(), index=False)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE INDEX IF NOT EXISTS ix_orders_id ON orders(id)")
        conn.execute("CREATE TABLE IF NOT EXISTS customers (id INTEGER, name TEXT, city TEXT)")
        count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        if count == 0:
            conn.executemany(
                "INSERT INTO customers (id, name, city) VALUES (?, ?, ?)",
                [(1, "张三", "北京"), (2, "李四", "上海"), (3, "王五", "广州")],
            )


def seed_demo() -> None:
    if os.environ.get("DB_PREP_SEED", "1") == "0":
        return
    path = DATA_DIR / "examples" / "shop.sqlite"
    _ensure_sqlite(path)
    db = session()
    try:
        source = db.query(DataSource).filter(DataSource.name == EXAMPLE_NAME).first()
        if source is None:
            source = DataSource(
                name=EXAMPLE_NAME,
                db_type="sqlite",
                conn_url_encrypted=encrypt_conn_url("sqlite:///" + path.as_posix()),
                description="本地示例库，表 orders：含空客户、重复客户和空金额。",
                last_test_ok=True,
                last_test_message="连接成功",
            )
            db.add(source)
            db.flush()
            frame = _example_frame()
            dataset = Dataset(
                name="订单取数",
                source_id=source.id,
                sql=EXAMPLE_SQL,
                row_count=int(len(frame)),
                columns_json=json.dumps(list(frame.columns), ensure_ascii=False),
            )
            db.add(dataset)
            db.flush()
            SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
            csv_path = SNAPSHOT_DIR / f"{dataset.id}.csv"
            frame.to_csv(csv_path, index=False)
            dataset.storage_path = str(csv_path)
            db.add(
                QueryJob(
                    source_id=source.id,
                    dataset_id=dataset.id,
                    sql=EXAMPLE_SQL,
                    status="succeeded",
                    row_count=int(len(frame)),
                )
            )
            db.add_all(
                [
                    CleanJob(
                    name="删除空客户名",
                    dataset_id=dataset.id,
                    rule_json=json.dumps([{"op": "drop_na", "cols": ["customer"]}], ensure_ascii=False),
                    target_source_id=source.id,
                    target_table="orders",
                    write_mode="upsert",
                    upsert_key="id",
                    status="succeeded",
                    row_count=4,
                ),
                CleanJob(
                    name="只保留已支付",
                    dataset_id=dataset.id,
                    rule_json=json.dumps(
                        [{"op": "filter_eq", "col": "status", "value": "paid"}],
                        ensure_ascii=False,
                    ),
                    target_source_id=source.id,
                    target_table="orders",
                    write_mode="upsert",
                    upsert_key="id",
                    status="succeeded",
                    row_count=4,
                ),
                CleanJob(
                    name="写回缺失表",
                    dataset_id=dataset.id,
                    rule_json="[]",
                    target_source_id=source.id,
                    target_table="orders_missing",
                    write_mode="append",
                    upsert_key="id",
                    status="failed",
                    error="no such table: orders_missing",
                    row_count=0,
                ),
            ]
        )
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        customers = pd.read_sql("SELECT id, name, city FROM customers", "sqlite:///" + path.as_posix())
        if db.query(Dataset).filter(Dataset.name == "客户取数").first() is None:
            extra = Dataset(
                name="客户取数",
                source_id=source.id,
                sql="SELECT id, name, city FROM customers",
                row_count=int(len(customers)),
                columns_json=json.dumps(list(customers.columns), ensure_ascii=False),
            )
            db.add(extra)
            db.flush()
            extra_path = SNAPSHOT_DIR / f"{extra.id}.csv"
            customers.to_csv(extra_path, index=False)
            extra.storage_path = str(extra_path)
        if db.query(PrepRule).count() == 0:
            db.add_all(
                [
                    PrepRule(
                        kind="source",
                        name="删除空客户名",
                        description="源表清洗：去掉客户名为空的订单。",
                        definition=json.dumps([{"op": "drop_na", "cols": ["customer"]}], ensure_ascii=False),
                    ),
                    PrepRule(
                        kind="secondary",
                        name="只保留已支付",
                        description="二次清洗：status 等于 paid。",
                        definition=json.dumps(
                            [{"op": "filter_compare", "col": "status", "cmp": "==", "value": "paid"}],
                            ensure_ascii=False,
                        ),
                    ),
                    PrepRule(
                        kind="agg",
                        name="订单关联客户城市",
                        description="主表 main 按 customer 左连接附加表 extra 的 name。",
                        definition=json.dumps(
                            [{
                                "op": "join",
                                "left": "main",
                                "right": "extra",
                                "left_on": "customer",
                                "right_on": "name",
                                "how": "left",
                                "into": "main",
                            }],
                            ensure_ascii=False,
                        ),
                    ),
                    PrepRule(
                        kind="construct",
                        name="金额空值填0",
                        description="特征构造：amount 空值记为 0。",
                        definition=json.dumps([{"op": "fill_zero", "cols": ["amount"]}], ensure_ascii=False),
                    ),
                ]
            )
        db.commit()
    finally:
        db.close()
