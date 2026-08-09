# platform/tests/authoring.py — 23 assertions

**Proves:** nothing an automation has ever been is destroyed, and a hand-written
recipe is a first-class way in — held to exactly the same validation as a
recorded one.

| Id | What it proves |
|---|---|
| V-00 | Registered and signed in |
| V-01, V-02 | A YAML recipe publishes without any recording, and appears in the catalogue |
| V-03 | A recipe with **no submit step** is refused |
| V-04 | A `key` that isn't one of the inputs is refused |
| V-05, V-06 | Malformed YAML and an empty upload are refused |
| V-07, V-08 | v1's recipe downloads, as an attachment |
| V-09, V-10 | Re-uploading adds v2; both versions are listed |
| **V-11** | **v1 still returns its ORIGINAL body after v2 is published** |
| V-12 | v2 returns the new body |
| V-18, V-19 | A generated sample has the right columns and **distinct keys per row** |
| V-20 | An author-supplied sample is served in preference to a generated one |
| V-21, V-22 | A sample with wrong columns is refused, and the good one survives |
| V-13…V-17 | Retiring shows the reason, removes it from the catalogue, blocks runs, keeps every version downloadable, and can be undone |

## Notable

**V-11 is why the feature exists.** Before it, `version` incremented while the
recipe file was overwritten in place — a version number counting up while the
thing it numbered was destroyed. That is worse than no versioning, because it
looks like a record.

**V-03 caught a real bug.** The upload route defaulted `submit_index` to 0 when
no submit step was declared, silently marking the opening `goto` as the moment of
submission — a practice run would stop before doing anything, and a real run
would report a record as entered the instant it navigated.

**V-19 caught another.** The generated sample had two identical rows including
the key column, so the file whose whole job is to demonstrate the product would
have tripped the duplicate guard on a user's first upload.
