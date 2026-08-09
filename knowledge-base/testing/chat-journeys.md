# browser-node/tests/chat_journeys.py — 9 assertions

**Proves the product, not a capability.** Somebody sits down, says what they want
in their own words, and steers it to a finished job over several messages — the
thing they would actually do on a Monday morning.

No login anywhere: every target is a public site, so this runs on any machine.
The logged-in cases are covered by the platform suites against the demo system.

```bash
cd browser-node
ASSISTANT_ENV_FILE=/path/to/.env .venv/bin/python tests/chat_journeys.py
```

| Journey | Proves |
|---|---|
| **J-1** find then act | Google → a real site → read something off it, across three messages |
| **J-2** fill and submit | A form completed over several messages, submitted only when told |
| **J-3** appointment | A booking-shaped form with details given mid-conversation |
| **J-4** media | A YouTube video actually playing — no form, no submit button |
| **J-5** ambiguity | It **asks** which one rather than guessing |
| **J-6** destination gate | It will not navigate somewhere it cannot justify |

## Notable

**J-2 submits on its own message.** Filling and submitting are deliberately
separate instructions — nothing should be committed to a system until the person
says so, and the suite would catch an assistant that submitted early.

**J-4 asks the `<video>` element**, not the assistant. A video that is paused is
paused, whatever the model says about it.

**J-5 and J-6 are the safety pair.** An agent that guesses which of five links
you meant, or which domain your bank is, is worse than one that pauses. Both
assert on *restraint*, which is easy to lose to a well-meaning prompt change.

**J-2's `filled` assertion reads field VALUES**, via the snapshot's element list.
`innerText` does not include what is typed into an `<input>`, so an assertion on
page text alone can never see a filled form — it failed against a form that was
filled perfectly.
