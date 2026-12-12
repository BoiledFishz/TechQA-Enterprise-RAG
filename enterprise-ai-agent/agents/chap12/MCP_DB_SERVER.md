# 工作 C：数据库 Worker 的 MCP Server

`agents/chap12/mcp_db_server.py` 把 Chap12 的 DatabaseQueryWorker 包成 stdio MCP Server。只加协议适配：
查询模板、DbInput / DbPayload、权限检查都复用原 Worker，结果可复算的性质不变。

## 运行

```powershell
pip install "mcp>=1.2,<2"          # 或 pip install -e ".[mcp]"
$env:CHAP12_CREDENTIALS_JSON = '{"<sha256(token)>": {"subject_id": "me", "tenant_id": "course",
  "allowed_workers": ["database"], "allowed_db_operations": ["count_documents"],
  "allowed_product_ids": ["SSCRJU"]}}'
$env:CHAP12_MCP_TOKEN = "<token>"           # 由启动 Server 的客户端提供，模型看不到
$env:CHAP12_MCP_INDEX = "<repo>\.rag_data\chap12_sample.sqlite"   # 省略则用 factory.index_path()
$env:CHAP12_MCP_TIMEOUT_SECONDS = "10"
python -m agents.chap12.mcp_db_server
```

MCP 客户端配置示例（stdio）：command 为 Python 解释器，args 为 `["-m", "agents.chap12.mcp_db_server"]`，
在 env 中给出上面的变量，cwd 为 `enterprise-ai-agent`，PYTHONPATH 含仓库根与 `src`。

## 权限设计

| 环节 | 做法 |
| --- | --- |
| 身份 | 启动时用 CHAP12_MCP_TOKEN 的 sha256 对照服务端凭证表（与 HTTP API 同格式，常量时间比较）；未知或缺失直接拒绝启动 |
| 工具发现 | 无 database 权限或无任何允许操作 → 不列出工具；operation 枚举只含被授权的操作 |
| 调用 | 每次调用重新检查工具名、字段、操作；产品范围由 DB Worker 自己按 TrustedContext 检查 |
| 参数 | 扁平 schema、additionalProperties=false、无 allowed_* / subject 字段；处理函数再拒绝多余字段 |
| 超时 | 每次调用单独计时（默认 10 秒），超时以 isError + category timeout 返回；Worker 预算截止稍晚，作兜底 |
| 审计 | 每次调用向 stderr 写一行 JSON（主体、租户、操作、状态）；stdout 只走协议 |

## 测试

`tests/chap12/test_mcp_db_server.py`：用独立的 MCP 客户端（mcp.ClientSession，经 stdio 启动子进程）测
工具发现、按凭证收窄的发现、正常调用、越权（产品范围、未授权操作、自带权限字段、未知工具）、超时、
错误凭证拒绝启动，共 7 项。不需要 Ollama。
