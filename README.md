# Two-Reader

A harness for [Physical-Engineering's Last Exam](https://github.com/google-research/ple), built on the kit's `pi-opus` sample and the [Pi](https://github.com/badlogic/pi-mono) coding agent (1.1.0).

An agent that checks its own work repeats its own misreading. Here two sessions read the task documents separately, Python compares their requirement lists, and only the rows that differ are read again. The agent designs from the merged list, and a fresh session tests the finished files against it.

| File | Purpose |
|---|---|
| `harness.py` | The phases: read, compare, adjudicate, work, recover, check, repair |
| `ledger.py`, `units.py` | Compare and merge requirement rows, with unit conversion and design margins |
| `delivery.py` | Find required files, test that they open, back up and restore them |
| `modelproxy.py` | Wait out rate limits, retry server errors, notice a used-up daily quota |
| `prompts.py` | All prompts |
| `task-tools.ts`, `taskbridge.py`, `serve.py` | From the sample; `task-tools.ts` gained a read-only mode |

Switches in `submission.yaml`: `RECOVERY`, `TWO_READER`, `MARGIN`, `THINKING_LEVEL`, `TOTAL_SEC`.

Tests and results: [ple-two-reader-lab](https://github.com/ashike24/ple-two-reader-lab). Licence: Apache-2.0. Files from the sample keep Google's notice. AI tools helped to write this code.
