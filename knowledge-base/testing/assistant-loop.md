# browser-node/tests/assistant_loop.py — 14 assertions

**Proves:** the agent loop itself — snapshot, action, execution, and every safety
rail — using a **scripted planner** and no API key.

The loop is the part most likely to have bugs and the part that must never be
untestable because a provider isn't configured. `ScriptedPlanner` returns a fixed
sequence, so these run anywhere.

```bash
cd browser-node && .venv/bin/python tests/assistant_loop.py
```

| Id | What it proves |
|---|---|
| A-00 | Reports whether a real planner is available |
| A-01 | A page snapshot finds its interactive elements |
| A-02 | Elements carry stable refs |
| A-03 | Fields are identified by their **visible names** |
| A-04 | Dropdown options are captured |
| A-05 | A scripted plan runs to `done` |
| A-06 | A record actually reaches the target system |
| A-11 | A table comes back **structured** — headers and rows, not prose |
| A-12 | Prose is trimmed when a table is present (no duplicate payload) |
| A-13 | The **real** row count is reported, not just how many fit |
| A-07 | A bad ref is fed back to the model, not fatal |
| A-08 | Repetition halts after 4 steps, not 30 |
| A-09 | The step limit is honoured |
| A-10 | Repeat submits are refused; exactly one record entered |

## Notable

**A-10 is the commercial one.** Re-clicking Save is how an agent puts a duplicate
into a system of record. The refusal lives in the harness, not the prompt — a
form that resets after saving looks unsaved, so the model *will* genuinely try
again, and asking it nicely does not stop a duplicate.

**A-13 exists because a cap that looks like the whole truth is a lie.** A model
told it has 40 rows when there are 80 will state a wrong total with complete
confidence.

**This suite signs itself in.** It used to rely on a session that merely happened
to be there; the day something cleared cookies, six assertions failed pointing at
the snapshot code rather than at a login page.
