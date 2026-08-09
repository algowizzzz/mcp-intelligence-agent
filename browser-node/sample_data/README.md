# Sample data

Files for demonstrating and exercising the automations against the demo SaaS
(`browser-node/demo-saas`, port 8900). Customer ids `CUS-1001`–`CUS-1005` exist
in that system; currencies are `USD`, `GBP`, `EUR`, `JPY`; payment methods are
`BACS`, `SWIFT`, `CHEQUE`.

| File | Use it to show |
|---|---|
| `invoices-clean.csv` | The happy path — six invoices, all valid |
| `invoices-with-duplicate.csv` | **Nothing is entered twice.** `INV-2701` and `INV-2702` each appear twice; the second occurrence is skipped, not re-entered |
| `invoices-with-errors.csv` | **Failure is loud, not silent.** An unknown customer and a non-numeric amount fail with a reason and a screenshot, while the valid rows still go through |
| `supplier-payments-clean.csv` | A second automation, so the catalogue is not a one-trick demo |

The two "bad" files are the more convincing demo. Anyone can show software working
on clean data; what an operations manager is actually buying is what happens when
the data is wrong — and that it never quietly enters a record twice.

Start a **practice run** first: it fills every form in and submits nothing.
