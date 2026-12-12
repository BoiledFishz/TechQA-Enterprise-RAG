# 工作 C：数据库 Worker 的 MCP Server

`agents/chap12/mcp_db_server.py` 把 Chap12 的 DatabaseQueryWorker 包成 stdio MCP Server。只加协议适配：
查询模板、DbInput / DbPayload、权限检查都复用原 Worker，结果可复算的性质不变。

## 运行

```powershell
pip install "mcp>=1.30,<2"         # 或 pip install -e ".[mcp]"；只在 1.30.0 上验证过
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
| 超时 | 每次调用限制调用方的等待时间（默认 10 秒），超时以 isError + category timeout 返回。后台线程里的 SQLite 语句由 Worker 自己的截止时间（晚 1 秒，连接的 progress handler）中止，不是由响应超时直接中止 |
| 校验 | 由处理函数按工具 schema 校验（关闭 SDK 的预校验），保证被 schema 拒绝的请求也进入审计；未授权的 operation 归为 permission_denied，其余 schema 错误归为 invalid_input |
| 审计 | 每个 tools/call 请求结束时向 stderr 写且只写一行 JSON：主体、租户、工具（非本工具记为 unknown）、已知的 operation、终态 status 与 category；不写令牌和参数。异常也会记一行 internal |

## 可信启动边界

令牌、凭证表和索引路径都来自进程的启动环境。所以这套权限防的是 MCP 客户端和模型，不防启动 Server 的那一方：

- 必须由可信的启动器固定凭证表和索引位置，用户不能自己改这份配置。能改配置的人，就能给自己任意授权。
- 一个 Server 进程只服务一个主体（一个 stdio 会话对应一个用户）。不同主体用不同进程和不同令牌。
- 凭证只在启动时读取一次。撤销权限要重启对应的进程。
- MCP 和 HTTP API 用相同的凭证格式，但这不代表两个进程的授权来源相同；来源一致要靠部署保证。
- tenant_id 目前只用于审计。这一版在同一份 TechQA 快照上做产品级授权，没有做租户级数据隔离。
- 如果启动方不可信，应该改用由服务端持有策略和数据访问权的方式（例如 HTTP API，或带自身授权的远程 MCP Server）。

## 测试

`tests/chap12/test_mcp_db_server.py`：用独立的 MCP 客户端（mcp.ClientSession，经 stdio 启动子进程）测
工具发现、按凭证收窄的发现、正常调用、越权（产品范围、未授权操作、自带权限字段、未知工具）、超时、
错误或缺失凭证拒绝启动（退出码 2、stderr 提示、stdout 为空），以及每个请求恰好一条审计（四种拒绝、成功、超时、
处理异常）。不需要 Ollama。测试文件直接导入 mcp：没装 mcp 时会收集失败而不是静默跳过，运行前需安装 `.[mcp]`。
