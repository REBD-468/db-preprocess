def test_create_rule_and_pipeline(client, tmp_path):
    import pandas as pd

    source = tmp_path / "biz.sqlite"
    pd.DataFrame({"id": [1, 2], "customer": ["张三", None], "status": ["paid", "paid"], "amount": [3, 4]}).to_sql(
        "orders", f"sqlite:///{source.as_posix()}", index=False
    )
    pd.DataFrame({"id": [1], "name": ["张三"], "city": ["北京"]}).to_sql(
        "customers", f"sqlite:///{source.as_posix()}", index=False
    )
    created = client.post(
        "/sources/new",
        data={"name": "库", "db_type": "sqlite", "database": str(source), "description": ""},
        follow_redirects=False,
    )
    assert created.status_code == 303
    client.post("/fetch/run", data={"source_id": 1, "sql": "SELECT id, customer, status, amount FROM orders", "dataset_name": "订单"}, follow_redirects=False)
    client.post("/fetch/run", data={"source_id": 1, "sql": "SELECT id, name, city FROM customers", "dataset_name": "客户"}, follow_redirects=False)

    saved = client.post(
        "/rules/source/new",
        data={"name": "去空", "description": "", "definition": '[{"op":"drop_na","cols":["customer"]}]'},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    ran = client.post("/rules/1/run", data={"dataset_id": 1, "write_mode": "upsert", "upsert_key": "id"}, follow_redirects=False)
    assert ran.status_code == 303

    client.post(
        "/rules/agg/new",
        data={
            "name": "关联",
            "definition": '[{"op":"join","left":"main","right":"extra","left_on":"customer","right_on":"name","how":"left","into":"main"}]',
        },
        follow_redirects=False,
    )
    client.post(
        "/rules/secondary/new",
        data={"name": "已支付", "definition": '[{"op":"filter_compare","col":"status","cmp":"==","value":"paid"}]'},
        follow_redirects=False,
    )
    client.post(
        "/rules/construct/new",
        data={"name": "填零", "definition": '[{"op":"fill_zero","cols":["amount"]}]'},
        follow_redirects=False,
    )
    piped = client.post(
        "/jobs/pipeline/run",
        data={
            "name": "闭环",
            "source_rule_id": 1,
            "agg_rule_id": 2,
            "secondary_rule_id": 3,
            "construct_rule_id": 4,
            "dataset_id": 1,
            "extra_dataset_id": 2,
            "extra_alias": "extra",
            "write_mode": "replace",
            "target_source_id": 1,
            "target_table": "orders_out",
            "upsert_key": "id",
        },
        follow_redirects=False,
    )
    assert piped.status_code == 303
    tuned = client.post(
        "/jobs/settings",
        data={
            "fetch_batch_size": 1,
            "write_batch_size": 1,
            "page_mode": "keyset",
            "keyset_column": "id",
            "mem_danger_ratio_pct": 90,
            "parallel_shards": 2,
        },
        follow_redirects=False,
    )
    assert tuned.status_code == 303
    again = client.post("/rules/1/run", data={"dataset_id": 1, "write_mode": "upsert", "upsert_key": "id"}, follow_redirects=False)
    assert again.status_code == 303
    from app.db import PrepRun, session
    db = session()
    latest = db.query(PrepRun).order_by(PrepRun.id.desc()).first()
    assert "分块" in (latest.log or "")
    assert latest.processed_rows == 2
    assert "分页 keyset" in (latest.log or "")
    db.close()
    page = client.get("/jobs/pipeline")
    assert "闭环" in page.text
    assert "succeeded" in page.text
