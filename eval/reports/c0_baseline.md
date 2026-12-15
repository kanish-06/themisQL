# themisQL Evaluation Report

## Run provenance

| Field | Value |
| --- | --- |
| Config | C0 (full_ddl, glossary=off, repair=off, cost_gate=off) |
| Cases file | eval/cases/m1_draft.yaml |
| Split | dev |
| Model | gemini-3.1-flash-lite |
| Provider host | generativelanguage.googleapis.com |
| Schema fingerprint | fcd18fd747530799b8e5880cdf5d48dfd3c243e0ec577fdd16e0e6ffe9551feb |
| Statement timeout | 3s |
| Max rows | 200 |

## Summary

| Cases | Strict correct | Lenient correct | Errors | Strict accuracy | Lenient accuracy |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 12 | 10 | 10 | 0 | 83.3% | 83.3% |

## Execution metrics

| Metric | Value |
| --- | ---: |
| Valid SQL rate | 100.0% (12/12) |
| Latency p50 | 3809.9 ms |
| Latency p95 | 6575.6 ms |

## By split

| Split | Cases | Strict correct | Lenient correct | Errors | Strict accuracy |
| --- | ---: | ---: | ---: | ---: | ---: |
| dev | 12 | 10 | 10 | 0 | 83.3% |

## By tag

| Tag | Cases | Strict correct | Lenient correct | Errors | Strict accuracy |
| --- | ---: | ---: | ---: | ---: | ---: |
| aggregate | 5 | 3 | 3 | 0 | 60.0% |
| is_test | 1 | 1 | 1 | 0 | 100.0% |
| money_cents | 2 | 2 | 2 | 0 | 100.0% |
| multi_join | 5 | 4 | 4 | 0 | 80.0% |
| refund_fanout | 1 | 1 | 1 | 0 | 100.0% |
| single_table | 3 | 2 | 2 | 0 | 66.7% |
| stat_cd | 1 | 1 | 1 | 0 | 100.0% |
| top_n | 3 | 3 | 3 | 0 | 100.0% |
| trap_dependent | 4 | 4 | 4 | 0 | 100.0% |
| utc_local_date | 1 | 1 | 1 | 0 | 100.0% |

## By difficulty

| Difficulty | Cases | Strict correct | Lenient correct | Errors | Strict accuracy |
| --- | ---: | ---: | ---: | ---: | ---: |
| easy | 4 | 3 | 3 | 0 | 75.0% |
| medium | 7 | 6 | 6 | 0 | 85.7% |
| hard | 1 | 1 | 1 | 0 | 100.0% |

## By verdict

| Verdict | Cases | Share |
| --- | ---: | ---: |
| strict_match | 10 | 83.3% |
| lenient_match | 0 | 0.0% |
| mismatch | 2 | 16.7% |
| error | 0 | 0.0% |
