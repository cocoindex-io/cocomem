# Session retrieval: cocomem and AtMem on LongMemEval V1-S

This is a retrieval-only comparison of cocomem 0.1.5 with another local session-history tool, [AtMem](https://github.com/aetna000/atmem) (its 2.9 session-history build). It asks one question: does the tool's search put the right past session near the top? No model reads the hits and nothing is graded, so it says nothing about answer accuracy. The answer-accuracy runs in [`bench/longmemeval/`](../longmemeval/) and [specs/benchmark_plan.md](../../specs/benchmark_plan.md) measure something else and are not repeated here.

## Method

- Each of the 500 V1-S questions comes with its own history of about 50 sessions. The history was written as Claude Code session files in a fresh fake home, one per question.
- Each tool indexed that home from nothing and was asked the question twice: with the question text (**question**) and with the question cut down to content words by a fixed rule (**keywords**).
- Hits are turns; a session takes the rank of its best hit. 100 hits asked per search.
- A question counts as found at k when one of its evidence sessions (`answer_session_ids`) is among the first k distinct sessions. R_all needs every evidence session.
- The 30 abstention questions are left out, as in LongMemEval's own retrieval evaluation, which leaves 470.

Dataset: `xiaowu0162/longmemeval-cleaned`, revision `98d7416c24c778c2fee6e6f3006e7a073259d48f`, file `longmemeval_s_cleaned.json`, sha256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`.

Commands: `cocomem search <query> --all -n 100 --json` (with `COCOINDEX_DISABLE_USAGE_TRACKING=1`, search with `COCOMEM_NO_DAEMON=1`), and `atmem history search '<query>' --host claude --limit 100 --json`. Latency is the wall time of one search call, process start included. Machine: Apple M2, 8 CPUs, 16 GiB, macOS 26.5.2, Python 3.12.13, four questions at once.

## Results

| System | Query | R_any@1 | R_any@3 | R_any@5 | R_any@10 | R_all@5 | R_all@10 | MRR@10 | R_any@5 95% CI | Search p50 | Search p95 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| AtMem | question | 88.3 | 94.3 | 96.0 | 97.7 | 83.4 | 90.0 | 0.916 | 94.0–97.7 | 850 ms | 1.03 s |
| AtMem | keywords | 90.4 | 95.7 | 96.8 | 98.1 | 86.8 | 92.1 | 0.932 | 95.1–98.3 | 792 ms | 967 ms |
| cocomem | question | 84.9 | 92.1 | 94.3 | 96.8 | 81.5 | 87.4 | 0.891 | 92.1–96.4 | 1.89 s | 2.34 s |
| cocomem | keywords | 88.1 | 94.7 | 96.0 | 98.1 | 79.6 | 86.0 | 0.917 | 94.0–97.7 | 1.82 s | 2.34 s |

Percentages of the 470 questions. The interval is a percentile bootstrap of the mean (2,000 resamples, fixed seed). Neither tool returned zero hits on any question.

Indexing one question's history from nothing (about 50 sessions, about 500 turns):

| System | Index time p50 | Index time p95 | Index size mean |
|---|---|---|---|
| AtMem | 1.63 s | 2.42 s | 1.7 MiB |
| cocomem | 7.97 s | 9.41 s | 4.5 MiB |

By question type (R_any@5):

| Type | n | AtMem / question | AtMem / keywords | cocomem / question | cocomem / keywords |
|---|---|---|---|---|---|
| knowledge-update | 72 | 100.0 | 100.0 | 100.0 | 100.0 |
| multi-session | 121 | 96.7 | 98.3 | 94.2 | 96.7 |
| single-session-assistant | 56 | 100.0 | 100.0 | 100.0 | 100.0 |
| single-session-preference | 30 | 70.0 | 83.3 | 66.7 | 76.7 |
| single-session-user | 64 | 100.0 | 96.9 | 100.0 | 98.4 |
| temporal-reasoning | 127 | 95.3 | 95.3 | 92.1 | 94.5 |

Same questions, R_any@5:

| Query | Both | Only AtMem | Only cocomem | Neither |
|---|---|---|---|---|
| question | 440 | 11 | 3 | 16 |
| keywords | 447 | 8 | 4 | 11 |

The two tie on knowledge-update and single-session-assistant, and on R_any@10 with keyword queries. cocomem is ahead on single-session-user with keyword queries.

## Data and reproduction

- Per-question results (ids only, no question or session text), the full report and run metadata: [huggingface.co/datasets/atmem/session-retrieval-atmem-vs-cocomem-v1s](https://huggingface.co/datasets/atmem/session-retrieval-atmem-vs-cocomem-v1s).
- Harness: [`benchmarks/session_history`](https://github.com/aetna000/atmem/tree/release/2.9/benchmarks/session_history) in the AtMem repository. It needs no model and no API key:

```bash
python -m benchmarks.session_history.run --bench-dir <dir> --systems cocomem --cocomem-venv <dir>/cocomem-venv --jobs 4 --run-name v1s-full
python -m benchmarks.session_history.run --bench-dir <dir> --systems atmem --atmem-command <venv>/bin/atmem --atmem-setup '["history enable claude --json"]' --jobs 4 --run-name v1s-full
```
