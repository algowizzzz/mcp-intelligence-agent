# platform/tests/approvals.py — 13 assertions

**Proves:** separation of duties is enforced server-side, not merely displayed.

The claim being sold is that whoever runs a process cannot silently change or
self-approve it. That has to hold against a crafted request, not just a hidden
button.

| Id | What it proves |
|---|---|
| S-01…S-03 | Two users exist with different grants; run/author/approve are separate |
| S-04 | An automation can be marked as needing sign-off |
| S-05 | Starting it as a non-approver creates a **pending approval**, enters nothing |
| S-06 | The CSV rides along, so the run can start the moment it is released |
| S-07 | **The requester cannot approve their own request** |
| S-08 | Another user with `approve` can |
| S-09 | Declining leaves nothing entered |
| S-10, S-11 | On approval the run proceeds and the records land |
| S-12, S-13 | Both decisions appear in the audit log with who and when |

## Notable

S-07 is the assertion the whole feature exists for. It is checked by POSTing the
decision directly, not by looking for a disabled button — a control that is only
hidden in the UI is not a control.
