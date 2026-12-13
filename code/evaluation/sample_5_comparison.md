# Five-case Gemini sample comparison

Semantic allocation and leftover-budget checks against the supplied worked plans.

| Case | Allocation match | Unallocated budget match | Predicted placements | Reference placements |
|---|---|---|---|---|
| case_01 | PASS | PASS | ad_12 / scope_110: $55.00; ad_13 / scope_29: $110.00 | ad_12 / scope_110: $55.00; ad_13 / scope_29: $110.00 |
| case_02 | PASS | PASS | ad_04 / scope_40: $77.00; ad_05 / scope_54: $77.00 | ad_04 / scope_40: $77.00; ad_05 / scope_54: $77.00 |
| case_03 | PASS | PASS | ad_06 / scope_76: $73.00 | ad_06 / scope_76: $73.00 |
| case_04 | PASS | PASS | ad_16 / scope_69: $81.00 | ad_16 / scope_69: $81.00 |
| case_05 | PASS | PASS | ad_21 / scope_117: $87.00; ad_23 / scope_88: $74.00 | ad_21 / scope_117: $87.00; ad_23 / scope_88: $74.00 |

Exact allocation matches: 5/5.
Exact unallocated-budget matches: 5/5.

The evaluator result is in `sample_5_evaluation.md`.
