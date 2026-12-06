| Metric | AI every step | AI once per page | Ours (learn once) |
|---|---|---|---|
| jobs | 6 | 6 | 6 |
| tokens / run | 32434 | 2660 | 33191 |
| $ / run | 0.005096 | 0.000490 | 0.005215 |
| success % | 50.0 | 66.7 | 50.0 |
| time / run (s) | 34.4 | 15.3 | 37.8 |
| LLM calls / run | 25.3 | 1.8 | 25.8 |
| determinism | not measured | not measured | not measured |

Ours, by leg (learn = the first, paid run of a job; replay = every later run):

| Metric | learn | replay |
|---|---|---|
| jobs | 6 | 3 |
| tokens / run | 33191 | 0 |
| $ / run | 0.005215 | 0.000000 |
| success % | 50.0 | 100.0 |
| time / run (s) | 36.2 | 3.2 |
| LLM calls / run | 25.8 | 0.0 |
| determinism | not measured | not measured |
