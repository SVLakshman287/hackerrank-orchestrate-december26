# Campaign allocation agent

## Setup and reproduction

From the repository root, install Python dependencies and set `GEMINI_API_KEY` in the process environment. Do not put the key in source, traces, or archives.

```powershell
python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r code\requirements.txt; .\.venv\Scripts\python.exe code\main.py --input dataset\marketing_requests.csv --output output.csv --workers 1 --rpm 10
```

The equivalent command on macOS/Linux is `python3 -m venv .venv && .venv/bin/pip install -r code/requirements.txt && .venv/bin/python code/main.py --input dataset/marketing_requests.csv --output output.csv --workers 1 --rpm 10`.

To run the evaluator, use `.venv\Scripts\python.exe code\evaluation\evaluator.py --input dataset\marketing_requests.csv --output output.csv` (or `.venv/bin/python` on macOS/Linux).

The agent retrieves each case's brief, scopes, spend limits, delivery, outcome and secondary reports, completed tests, and video segments with `as_of` filtering before the decision call. A deterministic pre-score calculates CPA or outcome count, secondary-rate flags, caps, and ranked winners. The model receives this compact candidate table (target under 4,000 input tokens), not raw SQLite dumps, and returns a Pydantic-validated structured plan. Local mode is available without credentials for pipeline inspection and is intentionally conservative. Completed comparisons are evidence, not a mandatory significance gate: the supplied records generally do not include significance tests. Pending results cannot support allocation. Deterministic checks enforce scope/ad eligibility, caps, budget conservation, one winner per scope, and the requested secondary operator. Invalid proposals are repaired once and then fail closed.

Multimodal assets can be analyzed once per unique dataset-relative path with `--analyze-creatives`; results are stored in `cache/creative_analysis.json` and read into later decisions. Model calls use `gemini-2.5-flash-lite` with fallback to `gemini-2.5-flash`, a 35-second request timeout, RPM throttling, and exponential backoff on transient failures. (The lite model may be unavailable for some API accounts; a 404 immediately falls through to Flash.) Checkpoints include request fingerprints to prevent cross-input case-ID collisions. Per-case evidence and decision records are written under `traces/`. The evaluator writes one verdict per input case. Usage reporting records provider-reported tokens and estimated standard paid-tier token costs.

For a small validation run, add `--limit 5`, for example: `.venv\Scripts\python.exe code\main.py --input dataset\sample_marketing_requests.csv --output sample_pred.csv --workers 1 --rpm 10 --limit 5`.

Clear `code/cache/results_checkpoint.jsonl` before an intentional fresh run if input contents changed; completed IDs are resumed without repeat calls. Keep `.venv/`, secrets, and the supplied dataset out of `code.zip`.
