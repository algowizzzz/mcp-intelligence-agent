# 12 — Dictation

Talk instead of typing. `browser-node/app/speech.py`, and a **Speak** button in
the chat composer.

The transcript lands in the message box as ordinary editable text. **Nothing
sends itself.** A 31 MB model is decent, not perfect; a name it mishears should
cost one keystroke to fix, not one wrong record in a live system.

## What it runs on

**whisper.cpp** with `ggml-tiny.en-q5_1.bin` — **31 MB**, MIT licensed, on the
CPU. No API key, no account, no network call. The audio never leaves the laptop
it was spoken on.

Measured on an M-series Mac:

| | |
|---|---|
| A nine-second sentence | **0.4–0.5 s** |
| The *first* one after a boot | 18.1 s |
| Model | 31 MB |
| Binary | 3.2 MB (macOS), 10 MB with DLLs (Windows) |

That first 18 seconds is Metal compiling its shaders, and it is paid exactly
once. `speech.warm()` runs half a second of silence through the model when
browser-node starts, so nobody's first attempt at dictation looks like a hang.

## Why whisper and not Vosk

Vosk's small English model is a comparable 40 MB, is Apache-2.0, and streams —
words appear as you speak them, which is nicer. It was still the wrong choice
here, for one reason: **punctuation**.

The dictation this feature receives is instructions like *"Fill in the booking
form: Nadia Rahman, 020-7946077, 2026-11-24, pay by card."* Vosk returns that
lowercase, unpunctuated, with the digits spelled out as words. Repairing it
takes longer than typing it did. Whisper returns the commas, the capitals and
the numerals, and that is the entire job.

Accuracy at this size is honestly middling on proper nouns — "Nadia Rahman"
comes back as "Nadi Aratman". That is the expected trade and it is why the text
is editable before it is sent. `WHISPER_MODEL` points at `base.en` (57 MB) if
that is worth the disk to you; nothing in the code changes.

## Live, while you speak

The words appear as you say them. It is worth being clear about how, because it
is not streaming in the usual sense.

`MediaRecorder` emits a chunk every **900 ms**. On each one, the *entire*
recording so far goes back through whisper and the box is rewritten. There is no
sliding window and no partial-decoder state.

That sounds wasteful and is not — each pass costs about 0.4 s — and it buys two
things a true streaming recogniser of this size cannot:

- **Punctuation**, which was the reason for choosing whisper at all.
- **Hindsight.** A later pass hears the same audio with more context around it
  and corrects itself. Watch the digits:

```
 20%   Open the Acme billing invoice.
 35%   Open the Acme Billing Invoices page.
 50%   Open the Acme Billing Invoices page. Find the invoice for reference
 70%   Open the Acme Billing Invoices page. Find the invoice for reference 4072.
 85%   ... find the invoice for reference 4072, and tell me the total
100%   ... reference 4072, and tell me the total amount and the due date.
```

The text does not merely lengthen, it **improves** — an earlier pass heard
"reference 4000" and a later one fixed it. Appending partials would have frozen
that mistake in place.

Three rules keep it honest:

- **Never queue.** If whisper is still reading the last snapshot, skip this one.
  The next chunk is 900 ms away and will be a better snapshot anyway.
- **Drop stale answers.** Each pass carries a sequence number; one that lands
  after a newer one is discarded rather than allowed to rewind the text.
- **A failed partial is silent.** Half of them arrive before there is a
  decodable frame. An error banner flickering while you are still talking is
  worse than showing nothing yet, so `/api/transcribe?partial=1` returns empty
  text rather than a 503.

`baseText` is whatever was in the box when the microphone opened, so dictation
adds to what you had typed rather than eating it.

**This depends on a truncated webm being readable.** It is: headers arrive
first, clusters accumulate, and ffmpeg decodes what is there and complains about
the rest on stderr with a zero exit code. S-8 exists so that stays true.

## When it does not hear you

The first live use of this feature failed, and the log said `503` and nothing
else — no size, no reason, no way to tell a short recording from a broken codec.
Chasing that turned up something worse: **no application log line had ever
reached the log file at all.** `logging.basicConfig` runs when this module is
imported, uvicorn has already installed handlers by then, and basicConfig
quietly does nothing when handlers exist. Every `logger.info` in browser-node
had been going nowhere since the beginning. `force=True` fixes it; access logs
are unaffected because uvicorn's own loggers do not propagate to root.

Now a rejected recording says why, with its size, and never with its words:

```
WARNING | browser-node | transcribe: 600 bytes rejected — That recording was
         too short to make out — hold on a moment after pressing Speak, then talk.
WARNING | browser-node | transcribe: 0 bytes rejected — I didn't hear anything.
```

The two failures worth naming, because between them they are almost every one:

- **Nothing captured.** Speak and Stop pressed in quick succession, or Stop hit
  while the permission prompt was still up. The page now catches this before it
  sends anything.
- **A header-only blob.** MediaRecorder emits one if it is stopped before the
  first 900 ms chunk lands. ffmpeg's complaint about that is unreadable, so it
  is caught by size and answered in plain words.

Neither applies to partials, which stay silent by design.

## Where it runs, and why that matters

**browser-node, on the user's machine. Never the platform.**

This is the same rule as the chat transcript, for a sharper reason. Somebody
dictating *"log into billing, the password is..."* is not a hypothetical — it is
among the first things anyone tries — and **audio of a password is a password**.
It must not travel through the shared service whose one real claim is that it
holds nothing.

So the Speak button is the only thing on that page that does **not** go through
the platform proxy. It posts straight to `127.0.0.1:3003`, which needs a CORS
allowance — scoped to the platform's own origin and nothing else, via
`PLATFORM_ORIGINS`. A page on any other site cannot forge an `Origin` header,
and browser-node binds to loopback only.

Nothing is stored. A temp file dies with the request, and the transcript is
never logged — the same treatment typed messages get.

## What ships in the repo

Both binary and model are **committed**, because the deployment target is a
locked-down corporate server that will not be downloading anything:

```
browser-node/stt/
  models/ggml-tiny.en-q5_1.bin        31 MB   the model
  bin/darwin-arm64/whisper-cli       3.2 MB   built here; Apple ship no official binary
  bin/win-x64/whisper-cli.exe + DLLs  10 MB   official v1.9.2 release build
```

The macOS binary is statically linked and depends only on system frameworks
(`otool -L` shows Accelerate, Metal, libSystem — nothing from a build tree).

**ffmpeg is the one thing not vendored.** The browser records webm/opus because
that is what `MediaRecorder` produces; whisper wants 16 kHz mono PCM. If ffmpeg
is missing, `status()` reports unavailable and the UI simply does not show a
microphone — a mic button that fails when pressed is worse than no mic button.

Adding a Linux build is a matter of dropping `whisper-bin-ubuntu-x64` into
`bin/linux-x64/`; the lookup already expects it.

## Whisper hallucinates on silence

Record a moment of room tone and whisper does not return an empty string. It
returns **"you"**, or "Thanks for watching!", or "Bye" — the commonest captions
in its training data.

Those are filtered, but only when they are the *entire* transcript. Nobody
dictates a lone "you"; if they did, retyping it costs a keystroke, whereas a
phantom word inside an instruction to a system of record costs considerably
more. Bracketed markers like `[BLANK_AUDIO]` go the same way.

## Tested

`browser-node/tests/speech.py` — 11 assertions, no mocks anywhere. Each case
synthesises real audio with the system voice, encodes it exactly as the browser
would, and pushes it through the same path the button uses:

| | |
|---|---|
| S-1 | whisper is actually set up on this machine |
| S-2 | a real instruction comes back recognisable |
| S-3 | under 8 seconds, so it feels immediate |
| S-4 | capitalised and punctuated, not a word stream |
| S-5 | numbers come back as numerals |
| S-6 | silence yields nothing at all — not "you" |
| S-7 | an oversized recording is refused up front |
| S-8 | every partial of a growing recording transcribes |
| S-9 | the text grows as the audio does |
| S-10 | the finished pass has the digits right |
| S-11 | the slowest partial fits inside the 900 ms chunk interval |

macOS only, because `say` is what makes the audio; elsewhere it SKIPs rather
than fails.

**Not tested: the microphone itself.** `getUserMedia` needs a real device and a
real permission grant, so the browser half was exercised by posting a recorded
clip through the page's own code — which proved the cross-origin POST, the
endpoint, the transcription and the insertion, but not the capture. Somebody
should press the button once on a machine with a microphone.
