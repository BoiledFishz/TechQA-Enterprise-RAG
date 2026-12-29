# 故障演练

标准见 `specs/chap12-supervisor/fault_drills.md`。模型服务是假的，检验程序在故障下的行为，不代表真实 Ollama 会这样出错。生成：`python -m evaluation.chap12_fault_drill`。

29 种故障，19 种全部达标，10 种失守。

| 故障 | 整体状态 | 各部分 | 失守 |
| --- | --- | --- | --- |
| 模型服务连接被拒 | partial | rag failed（dependency_unavailable）；database completed | — |
| 模型服务 500（显存不足） | partial | rag failed（dependency_unavailable）；database completed | — |
| 模型服务一直不返回 | partial | rag timeout（timeout）；database completed | — |
| 响应中途断开 | partial | rag failed（dependency_unavailable）；database completed | — |
| 返回的不是 JSON | partial | rag failed（dependency_unavailable）；database completed | — |
| 只有改写失败 | completed | rag completed；database completed | 2 说明降级：没有提到“改写” |
| 只有选证据失败 | partial | rag failed（dependency_unavailable）；database completed | — |
| 只有判断失败 | partial | rag failed（dependency_unavailable）；database completed | — |
| 判断模型不存在（404） | partial | rag failed（dependency_unavailable）；database completed | — |
| 判断一直不返回 | partial | rag timeout（timeout）；database completed | — |
| 判断输出不合格式 | partial | rag failed（invalid_evidence）；database completed | — |
| 判断输出被截断 | partial | rag failed（dependency_unavailable）；database completed | — |
| 只有向量失败 | completed | rag completed；database completed | 2 说明降级：没有提到“重排” |
| 向量含无效值 | partial | rag failed（invalid_input）；database completed | 2 说明降级：没有提到“重排”<br>6 恢复：之后报 partial，与故障前不同 |
| 只有产品选择失败（纯数据题） | no_data | database no_data（clarification_required） | 1 如实：database 报 no_data（clarification_required）<br>1 如实：整体报 no_data |
| 只有产品选择失败（解释加数据） | completed | rag completed；database completed | 2 说明降级：没有提到“产品选择” |
| 数据库锁 0.5 秒后恢复 | completed | rag completed；database completed | — |
| 数据库一直锁 | timeout | rag timeout（timeout）；database timeout（timeout） | — |
| 数据库一直锁（需要推断产品） | timeout | database timeout（timeout） | — |
| 索引文件被截断 | failed | rag failed（internal）；database failed（dependency_unavailable） | 3 归类：rag 报 internal |
| 索引文件损坏 | failed | rag failed（internal）；database failed（dependency_unavailable） | 3 归类：rag 报 internal |
| 索引文件损坏（需要推断产品） | failed | database failed（internal） | 3 归类：database 报 internal |
| 模型不返回时客户端断开 | cancelled | — | — |
| 模型宕机时同时来 7 个请求 | partial | — | — |
| 启动时索引不存在 | refused: FileNotFoundError | — | — |
| 启动时索引是坏文件 | refused: DatabaseError | — | 启动：没说清原因（file is not a database） |
| 启动时索引被截断 | refused: DatabaseError | — | 启动：没说清原因（database disk image is malformed） |
| 启动时索引没有建完 | refused: ValueError | — | — |
| 启动时索引内容被改过 | refused: RuntimeError | — | — |
