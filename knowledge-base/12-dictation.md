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

`browser-node/tests/speech.py` — 7 assertions, no mocks anywhere. Each case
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

macOS only, because `say` is what makes the audio; elsewhere it SKIPs rather
than fails.

**Not tested: the microphone itself.** `getUserMedia` needs a real device and a
real permission grant, so the browser half was exercised by posting a recorded
clip through the page's own code — which proved the cross-origin POST, the
endpoint, the transcription and the insertion, but not the capture. Somebody
should press the button once on a machine with a microphone.
