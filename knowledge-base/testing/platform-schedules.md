# platform/tests/schedules.py — 10 assertions

**Proves:** a recurring run enters what is new and never re-enters what it
already did.

| Id | What it proves |
|---|---|
| D-00 | Org ready, signed in |
| D-01 | A schedule can be created against an automation |
| D-02 | It reports when it is next due |
| D-03 | Firing it runs the file and enters the rows |
| D-04 | The records land in the target system |
| D-05 | Firing again with the **same** file enters nothing new |
| D-06 | The user is told plainly why nothing happened |
| D-07 | Adding one row to the file enters **only** that row |
| D-08 | Row-level results are recorded per fire |
| D-09 | A schedule can be paused |

## Notable

**D-05 and D-07 are the point.** Per-batch idempotency cannot help here: each
fire is a new batch, so without the cross-run `schedule_keys` ledger a daily job
would re-enter yesterday's rows every morning.

`settle()` runs before every fire and an overlapping fire is refused — two quick
fires used to re-enter rows because the ledger was only written on the 30s tick.
