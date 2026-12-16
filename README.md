# 数据清洗-demo

可嵌入的 B 端链路：数据源设置 → 数据库取数 → 数据作业，另有帮助。没有登录和 SSO。连接串加密保存，预览和取数只执行只读 SQL。

## 运行

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app.main:app --port 8765
```

打开 http://127.0.0.1:8765 。嵌入时使用 `?embed=1`。

元数据在 `data/app.db`，加密密钥在 `data/secret.key`，这两项目录已忽略，不要提交。

支持 SQLite、MySQL、OceanBase、PostgreSQL。达梦需要另行安装 `dmPython`。

页面配色和左侧导航对齐 ml-platform 的业务界面（白底侧栏、`#367AFF` 选中态、浅灰内容区）。本仓库不包含 Sandbox / sandbox341 主题文件。
