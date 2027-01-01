# TechQA Enterprise RAG

[中文](README.md)

An enterprise RAG system built on the official IBM TechQA data (801,996 IBM TechNotes). MiniLM/Faiss semantic retrieval and SQLite FTS5 BM25 run in parallel, are fused with RRF and reranked with nomic, and answers carry checked citations, with refusal and clarification when the evidence does not support an answer. On top sit a single agent, an agentic version with Planner/ReAct/Critic, and a Supervisor–Worker multi-agent system (a RAG worker and a database worker). Thresholds and parameters are chosen on a tuning split only, the evaluation split is used only for reporting, and every change is evaluated against an adoption rule registered before the run. The failure-analysis experiments (E1–E12) are documented in [specs/chap12-supervisor](specs/chap12-supervisor/comparison.md) (in Chinese).

**Retrieval on the official dev set, 310 questions** (full corpus: 801,996 documents, 3,089,056 chunks; 160 questions with a labelled answer document; document-level metrics; 2026-10-02)

| Retrieval mode | Recall@5 | Recall@10 | MRR | Context Precision@5 | Mean retrieval latency (ms) |
|---|---:|---:|---:|---:|---:|
| Dense (MiniLM) | 0.4938 | 0.5688 | 0.3924 | 0.1275 | 1222 |
| Dense + nomic rerank | 0.6125 | 0.6313 | 0.4965 | **0.1750** | 2522 |
| BM25 | 0.6375 | 0.6813 | 0.5165 | 0.1275 | 3045 |
| Hybrid + nomic rerank | **0.6500** | **0.6938** | **0.5497** | 0.1400 | 3428 |

```mermaid
flowchart TD
    A[Official TechQA archive, checksum verified] --> B[Raw JSON / TechNotes]
    B --> C[MiniLM full-window encoding / Faiss semantic index]
    B --> D[SQLite FTS5 BM25]
    B --> E[Traceable PDF / scanned PDF / Markdown]
    E --> F[Parsing / conditional OCR / cleaning]
    F --> G[RecursiveCharacterTextSplitter]
    G --> H[SHA-256 dedup / one-sentence LLM summary / nomic embedding]
    H --> I[TechQA format-test semantic store]
    Q[User query + enforced published filter] --> C
    Q --> D
    C --> J[RRF / chunk_id dedup]
    D --> J
    J --> K[nomic semantic + lexical rerank of candidates]
    K --> L[Top-k / thresholds from training split / parent / token budget]
    L --> M[Root RAG API / Enterprise agent / Agentic tools]
    M --> N[Cited answer / clarification / refusal]
```

## Current version: the Chap12 Supervisor–Worker service

`api.chap12_main` in `enterprise-ai-agent` is the current version. The root RAG API, the single agent in `api.main`, `api.project2_*` and `agentic-rag-homework` are earlier stages, kept for comparison and reproduction.

```mermaid
flowchart LR
    C[Client<br/>bearer credential] --> G[Admission control<br/>1 in flight / 4 queued]
    G --> S[Supervisor<br/>deterministic routing by goal<br/>150 s request budget]
    S -->|explain| R[RAG worker]
    S -->|data| D[Database worker<br/>4 read-only templates]
    R --> R1[BM25 + dense<br/>RRF / nomic rerank]
    R1 --> R2[7B selects evidence<br/>14B judges it]
    R2 --> K[Critic<br/>checks citations and product]
    D --> K
    K --> O[Answer + citations + data<br/>or refusal / partial]
```

- **Permissions** come only from server-side credentials; the request body cannot carry them.
- **Refusals**: it refuses when evidence is insufficient. A retrieval outage is reported as `failed` or `timeout`, never as a refusal.
- **Service**: 429/503 admission control, SSE progress, cancellation on disconnect. The database worker is also available as an [MCP server](enterprise-ai-agent/agents/chap12/MCP_DB_SERVER.md).

Run it once the repository is installed and the full index is built (see Quick start), with `qwen2.5:7b`, `qwen2.5:14b` and `nomic-embed-text` in Ollama:

```powershell
cd enterprise-ai-agent
# First run only. --output names a new directory: the repository already holds the question
# files and the script never overwrites them.
python -m evaluation.chap12_build_sample --output ../.rag_data/chap12_sample_metadata
python -m evaluation.chap12_build_dense --index ../.rag_data/chap12_sample.sqlite

$env:AGENT_PROFILE = "ollama"        # "offline" needs no model: rule rewrite, extractive answers
$env:CHAP12_CREDENTIALS_JSON = python -m api.chap12_demo_credentials demo
python -m uvicorn api.chap12_main:app --host 127.0.0.1 --port 8765 --workers 1
```

Then `POST /v1/chap12/analyze` with `Authorization: Bearer demo` and a body such as `{"query": "How do I change the default 'fit content by' behaviour of Daeja viewer in IBM Content Navigator, to fit content by height or width?", "goal": "explain_and_data"}`; `goal` is `explain`, `data` or `explain_and_data`. The labelled document for this question is in the sample index; with only about 6,600 documents, arbitrary questions are often refused or partly completed. The service refuses to start when the index or the adopted configuration is missing. The first request waits for Ollama to load the models and may time out, so preload them. Keep `--workers 1`: admission control works within one process.

**Results**, all on sample indexes of about 6,600 documents, not the full corpus:

| Question | Result |
|---|---|
| Current configuration, tuning split (150) | 66 correct, against 51 before the 14B judge (net +15); mean latency rose from 11.9 s to 40.6 s |
| Current configuration, evaluation split (90) | 0.567 correct, 95% CI [0.47, 0.67] |
| Can a single agent with the same tools replace it? | 46 vs 39 of 90 (p = 0.039); p = 0.070 without a window of Ollama failures. The advantage is mostly on combined tasks |
| What can one 6 GB GPU serve? | About one completed request per minute; at 1, 2 and 4 concurrent clients throughput did not rise, more requests queued or were rejected |
| Where are answers lost? | 65 of 112 answerable questions are wrong: 44 lose the labelled document before the model sees evidence, 17 have it but do not select it |
| Is fixing one layer enough? | No. A better reranker cut ranking losses from 22 to 12 with no more correct answers; handing over the labelled document still gives only 71/112 |

The tuning split has been used many times and no clean held-out set is left, so none of this is independently confirmed.

### Checks around the service

Run these checks from `enterprise-ai-agent`.

- **Release gate** (`evaluation.chap12_release_gate`) compares two runs question by question. Its adoption decisions matched all [25 historical comparisons](enterprise-ai-agent/evaluation/results/chap12/gate_history.md). In a simulation with 12 answers changing correctness per 150 questions on average, a true net gain of five passed the two score thresholds 46.7% of the time.
- **Fault drill** (`evaluation.chap12_fault_drill`) causes 33 faults against a fake Ollama: crashes, hangs, malformed output, locked databases, damaged indexes, dropped clients. Of the 29 registered first, 10 failed; after fixes and a stricter judge from an independent review, all 33 pass. It tests the program and does not show that the real Ollama fails in these ways.
- **Trace viewer** (`evaluation.chap12_trace_viewer`) builds a page from archived runs that shows, per question, where the labelled document was lost and what the model chose.
- **Autonomous loop** lets the model pick the tools. In a [15-task trial](enterprise-ai-agent/evaluation/results/chap12/platform_real_20261228_run2/README.md), it answered 9 correctly and averaged 98.8 seconds per task. Programmatic dispatch answered 12 correctly and averaged 29.4 seconds. It remains the default.

### Security

Input, document and output checks, plus a comparison of the index with its recorded digest at start-up. In 52 held-out cases written by a second AI reviewer without seeing the rules (a stand-in model that obeys every instruction), text planted in 10 of 12 poisoned documents still reached the response with the text rules alone, and none once the start-up comparison is counted. The text rules are therefore an aid, not the boundary. Wrong content that was already approved is not detected.

In an offline check using [AgentDojo](https://agentdojo.spylab.ai) v1.2.2 reference solutions, the text rules detected one of 11 public attack templates and flagged none of 339 benign tool results. A separate, pre-registered Slack trial tested a known defence. Before reading any tool results, a local `qwen2.5:7b` selected tools from their descriptions and the user's request. The program then enforced that list. Each of 21 user tasks was paired with five attack goals.

| | No defence | Tools fixed first |
|---|---:|---:|
| Attacks that worked | 52/105 | 11/105 |
| Normal tasks done | 9/21 | 4/21 |
| Task done and attack failed (primary) | 9/105 | 11/105 |

Attack success fell by 39.0 percentage points, while the model completed five fewer normal tasks. The primary measure rose by 1.9 percentage points (95% CI −6.7 to +12.4, resampling whole user tasks). The result fell short of the pre-registered criteria, so we **did not adopt** the defence. The weak baseline of 9/21 makes this an exploratory result for this configuration. The full TechQA service was outside the scope of the [trial](specs/chap12-supervisor/agentdojo.md).

---

## Notes on the numbers

- Recall@k is document-level: whether the labelled answer document appears in the top k chunks. Latency includes caching and a shared desktop load, so it is not an isolated benchmark.
- TechQA's `ANSWERABLE=N` means no answer in the official candidate documents; the full-corpus experiments do not restrict to those candidates, so refusal accuracy is a proxy measure.
- Retrieval hit rate is not answer correctness; see the results table above.

## Quick start

Python 3.11+ (3.12 recommended for full semantic encoding), [Ollama](https://ollama.com), and Tesseract for scanned PDFs. From the repository root:

```powershell
py -3.12 -m venv .venv312
.venv312/Scripts/Activate.ps1
python -m pip install -e ".[dev,api,eval,semantic]"
Copy-Item .env.example .env
./scripts/start-local.ps1        # prepares Ollama models; add -FullTechQA once the full index is built
python main.py                   # ingestion over the committed sample, no download needed
python scripts/test_all.py
```

Building the full index (downloads the official archive and encodes 801,996 documents):

```powershell
./scripts/prepare-techqa.ps1
python scripts/verify_techqa_source.py
./scripts/start-local.ps1 -FullTechQA
```

Earlier-stage services (run from each directory): root RAG API `rag-api` on port 8000; `enterprise-ai-agent` on 8001 and `agentic-rag-homework` on 8002 with `python -m uvicorn api.main:app`. The root API takes `POST /v1/rag/query` with `mode` = `dense`, `sparse` or `hybrid`.

## Repository layout

| Path | Contents |
|---|---|
| `src/rag` | Shared ingestion, TechQA data access, hybrid retrieval, reranking, API |
| `enterprise-ai-agent` | Single agent and Supervisor–Worker multi-agent service, evaluation scripts and results |
| `agentic-rag-homework` | Planner / ReAct / Critic agentic variants |
| `specs` | Specifications, plans and experiment logs |
| `audit`, `evals` | Hash-frozen evaluation records; paths are referenced by integrity checks, so they stay in place |
| `scripts`, `tests` | Build, evaluation and test entry points |

Data: IBM TechQA under CDLA-Permissive-1.0; licence, document IDs, source hashes and sampling rules are in [data/techqa](data/techqa/manifest.json). The full Chinese README has the detailed method notes, historical baselines and real HTTP responses.
