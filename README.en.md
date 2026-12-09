# TechQA Enterprise RAG

[中文](README.md)

An enterprise RAG system built on the official IBM TechQA data (801,996 IBM TechNotes). MiniLM/Faiss semantic retrieval and SQLite FTS5 BM25 run in parallel, are fused with RRF and reranked with nomic, and answers carry checked citations, with refusal and clarification when the evidence does not support an answer. On top sit a single agent, an agentic version with Planner/ReAct/Critic, and a Supervisor–Worker multi-agent system (a RAG worker and a database worker). Thresholds and parameters are chosen on a tuning split only, the evaluation split is used only for reporting, and every change is evaluated against an adoption rule registered before the run. The latest round of failure-analysis experiments (E1–E11) is documented in [specs/chap12-supervisor](specs/chap12-supervisor/comparison.md) (in Chinese).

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

---

## Notes on the numbers

- Recall@k is document-level: whether the labelled answer document appears in the top k chunks. Latency includes caching and a shared desktop load, so it is not an isolated benchmark.
- TechQA's `ANSWERABLE=N` means no answer in the official candidate documents; the full-corpus experiments do not restrict to those candidates, so refusal accuracy is a proxy measure.
- Retrieval hit rate is not answer correctness. The multi-agent system answers about 66 of 150 tuning questions correctly; the E1–E11 experiments locate the main loss in evidence selection and judgement after retrieval, not in recall.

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

Services (run from each directory): root RAG API `rag-api` on port 8000; `enterprise-ai-agent` on 8001 and `agentic-rag-homework` on 8002 with `python -m uvicorn api.main:app`. The root API takes `POST /v1/rag/query` with `mode` = `dense`, `sparse` or `hybrid`.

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
