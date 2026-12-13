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
