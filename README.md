# Multi-Agent Marketing Budget Allocation System (HackerRank Orchestrate)

An autonomous multi-agent system built for the **HackerRank Orchestrate (December 2026)** challenge that allocates remaining campaign budgets across **30 client marketing campaigns** (`500` scored decision requests) using temporal-cutoff SQLite evidence, campaign briefs, A/B test outcomes, and multimodal creative analysis.

> **Detailed Solution Documentation:** See [`code/README.md`](./code/README.md) for full implementation notes, comparison logic, evaluator rules, and nondeterminism analysis.  
> **Challenge Specification:** See [`problem_statement.md`](./problem_statement.md) for the complete problem contract.

---

## Verified Evaluation & Run Results

| Metric | Verified Result | Artifact |
| :--- | :--- | :--- |
| **Scored Requests Evaluated** | **500 / 500 PASS** (`0 FAIL`) | [`output.csv`](./output.csv), [`code/evaluation/evaluation.md`](./code/evaluation/evaluation.md) |
| **Unique Creative Assets Cached** | **88 / 88 analyzed** (images & videos) | `code/cache/creative_analysis.json` |
| **Total LLM API Calls** | **716 calls** (`gemini-2.5-flash`) | [`code/evaluation/usage_report.md`](./code/evaluation/usage_report.md) |
| **Token Footprint** | **1,247,419** input / **303,520** output tokens (`<4,000` input tokens/decision) | [`code/evaluation/usage_report.md`](./code/evaluation/usage_report.md) |
| **Fault Tolerance** | SHA-256 request-fingerprinted checkpointing + rate-limit backoff | `code/main.py` |

---

## System Architecture

```mermaid
flowchart TD
    A[marketing_requests.csv<br/>500 Scored Cases + as_of Cutoff] --> B[Cutoff-Safe Retriever & Pre-Scorer<br/>code/tools.py]
    C[(8 SQLite Databases<br/>ads, scopes, delivery, outcomes,<br/>secondary, limits, ab_tests, video)] --> B
    D[Campaign Briefs<br/>30 Markdown Briefs] --> B
    E[Creative Media Assets<br/>88 Cached Analyses] --> B

    B -->|Compact Candidate Summary<br/>< 4,000 Tokens| F[Decision Agent<br/>code/agent.py + Gemini 2.5 Flash]
    F -->|Structured Pydantic JSON| G[Post-Decision Guardrails<br/>Budget Conservation & Cap Checks]
    G --> H[output.csv<br/>500 Campaign Plans]
    H --> I[Automated Evaluator<br/>code/evaluation/evaluator.py]
    I --> J[evaluation.md & usage_report.md<br/>500 PASS / 0 FAIL]
```

---

## Key Engineering Decisions

1. **Strict Temporal Cutoff Enforcement (`as_of`):** Every SQL query across the 8 SQLite databases filters delivery metrics, funnel outcomes, secondary metrics, and A/B test results strictly by `timestamp <= as_of` and excludes unconfirmed or pending outcomes to eliminate future data leakage.
2. **Hybrid Deterministic Pre-Scoring + LLM Reasoning:** Rather than passing raw SQLite tables into the prompt, `code/tools.py` deterministically filters ineligible ads and placements, enforces ad and scope spend caps, computes primary metric efficiency (CPA, ROAS, conversion counts), and flags secondary-metric ceiling violations. `code/agent.py` then passes a compact summary (`<4,000` tokens) to `gemini-2.5-flash` for contextual reasoning, creative/A/B synthesis, and structured JSON output.
3. **One-Time Multimodal Creative Caching:** All **88 unique image and video creative assets** in `dataset/media/` are inspected once and cached (`creative_analysis.json`), preventing redundant multimodal calls across the 500 requests.
4. **Crash-Safe Checkpointing & Quota Resilience:** Each request is fingerprinted with SHA-256 so interrupted runs resume cleanly from the last completed row, paired with request-per-minute throttling (`--rpm`) and exponential backoff for transient `503`/`429` API responses.

---

## Repository Structure

```text
hackerrank-orchestrate-december26/
├── code/
│   ├── main.py                     # CLI entrypoint, checkpointing, rate-limit & batch runner
│   ├── agent.py                    # Gemini 2.5 Flash decision agent & structured output schema
│   ├── tools.py                    # Cutoff-safe SQLite/brief retrieval & deterministic pre-scoring
│   ├── requirements.txt            # Python dependencies
│   ├── README.md                   # Detailed technical documentation
│   └── evaluation/
│       ├── evaluator.py            # Schema, budget, cutoff, and secondary-limit verifier
│       ├── evaluation.md           # Full 500-case evaluation report (500 PASS, 0 FAIL)
│       └── usage_report.md         # API call, token, and cost accounting report
├── dataset/                        # Campaign briefs, SQLite databases, media, and request CSVs
├── output.csv                      # Final generated plans for all 500 scored requests
├── log.txt                         # Append-only development session transcript
├── problem_statement.md            # Challenge specification
└── README.md                       # Project overview
```

---

## Quick Start & Reproduction

### 1. Environment Setup

```bash
git clone https://github.com/SVLakshman287/hackerrank-orchestrate-december26.git
cd hackerrank-orchestrate-december26

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r code/requirements.txt
```

### 2. Configure API Key

Set your Gemini API key via environment variable (never commit `.env` or keys to version control):

```powershell
$env:GEMINI_API_KEY="your-gemini-api-key"
```

### 3. Run Sample Validation, Full Pipeline, and Evaluator

```bash
# Run on the 37-case sample set
python code/main.py --input dataset/sample_marketing_requests.csv --output sample_pred.csv --workers 1 --rpm 12

# Run on all 500 scored requests (resumes automatically from checkpoint if interrupted)
python code/main.py --input dataset/marketing_requests.csv --output output.csv --workers 1 --rpm 12

# Verify all 500 generated plans
python code/evaluation/evaluator.py --input dataset/marketing_requests.csv --output output.csv
```
