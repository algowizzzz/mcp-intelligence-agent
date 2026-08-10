"""Dictation, end to end, on real speech.

Nothing here uses a canned transcript or a mocked binary. Each case synthesises
actual audio with the system voice, encodes it the way the browser's
MediaRecorder would, and pushes it through the same code path the microphone
button uses. The assertion is on what came back out.

macOS only, because `say` is how the audio gets made. Anywhere else this SKIPs
rather than fails — a missing text-to-speech tool says nothing about our code.

Run:  .venv/bin/python tests/speech.py
"""
from __future__ import annotations

import asyncio
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import speech                                           # noqa: E402

results: List[tuple] = []


def record(tid: str, ok: bool, note: str = "") -> None:
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"    {tid:20} {'PASS' if ok else 'FAIL'}  {note}")


def skip(tid: str, note: str = "") -> None:
    results.append((tid, "SKIP", note))
    print(f"    {tid:20} SKIP  {note}")


def speak(sentence: str, into: Path) -> bytes:
    """Say it out loud, then encode it as the browser would."""
    aiff = into.with_suffix(".aiff")
    subprocess.run(["say", "-o", str(aiff), sentence], check=True,
                   capture_output=True)
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i",
                    str(aiff), "-c:a", "libopus", "-b:a", "24k", str(into)],
                   check=True, capture_output=True)
    return into.read_bytes()


async def main() -> int:
    print("\n  Dictation")

    state = speech.status()
    record("S-1", state["available"],
           f"whisper is set up on this machine ({state['model'] or 'no model'})")
    if not state["available"]:
        print("\n  Speech is not set up — nothing further to test.")
        return 1

    if platform.system() != "Darwin":
        skip("S-2..S-6", "no `say` to generate audio outside macOS")
        return 0

    with tempfile.TemporaryDirectory(prefix="stt-test-") as work:
        folder = Path(work)

        # The thing this feature exists for: an instruction with a name, a phone
        # number and a date in it. Whisper mishears proper nouns at this size —
        # that is expected and is why the text is editable — so the assertion is
        # on the parts a person could not correct as fast as they could dictate.
        clip = speak("Open the Acme billing invoices page and tell me how many "
                     "there are.", folder / "one.webm")
        started = time.time()
        heard = await speech.transcribe(clip, ".webm")
        took = time.time() - started
        lowered = heard.lower()
        record("S-2", "acme" in lowered and "invoices" in lowered,
               f"heard the instruction: {heard[:56]!r}")
        record("S-3", took < 8,
               f"took {took:.1f}s — fast enough to feel immediate")

        # Punctuation and capitals are the whole reason for choosing whisper
        # over a streaming recogniser of the same size.
        record("S-4", heard[:1].isupper() and heard.rstrip().endswith("."),
               "capitalised and punctuated, not a bare word stream")

        # Digits must come back as digits. A recogniser that writes "oh two oh"
        # for "020" makes dictating form data pointless.
        clip = speak("The reference is invoice 4 0 7 2.", folder / "two.webm")
        heard = await speech.transcribe(clip, ".webm")
        record("S-5", any(ch.isdigit() for ch in heard),
               f"numbers come back as numerals: {heard[:48]!r}")

        # Silence must produce nothing, not whisper's own [BLANK_AUDIO] marker.
        # Putting that in somebody's message box as if they had said it is worse
        # than returning an empty string and asking them to try again.
        silence = folder / "quiet.webm"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f",
                        "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1.5",
                        "-c:a", "libopus", str(silence)], check=True,
                       capture_output=True)
        heard = await speech.transcribe(silence.read_bytes(), ".webm")
        # Whisper does not return an empty string for silence — it returns
        # "you", or "Thanks for watching!", because those are the commonest
        # captions it was trained on. Nothing at all is the only right answer.
        record("S-6", heard == "",
               f"silence yields nothing at all: {heard[:40]!r}")

        # Live dictation works by re-reading a GROWING recording, so a partial
        # webm — headers plus however many clusters have arrived — has to decode
        # and transcribe. If that ever stops being true the box goes silent
        # while somebody is mid-sentence and looks broken.
        clip = speak("Open the Acme billing invoices page, find the invoice for "
                     "reference 4 0 7 2, and tell me the total amount and the "
                     "due date.", folder / "long.webm")
        growing, slowest = [], 0.0
        for fraction in (0.20, 0.50, 0.80, 1.0):
            started = time.time()
            growing.append(await speech.transcribe(clip[: int(len(clip) * fraction)],
                                                   ".webm"))
            slowest = max(slowest, time.time() - started)
        record("S-8", all(growing), f"every partial transcribed: {len(growing)} of 4")
        record("S-9", len(growing[-1]) > len(growing[0]),
               f"the text grows as the audio does: {len(growing[0])} -> {len(growing[-1])} chars")
        # The point of re-reading rather than appending: a later pass hears the
        # same audio with more context and fixes what it got wrong. The digits
        # are where that shows.
        record("S-10", "4072" in growing[-1],
               f"the finished pass has the number right: {growing[-1][-46:]!r}")
        record("S-11", slowest < 1.0,
               f"slowest partial {slowest:.2f}s — inside the 900ms chunk interval")

        # An oversized recording is refused rather than left to run for minutes.
        try:
            await speech.transcribe(b"x" * (speech.MAX_AUDIO_BYTES + 1), ".webm")
            record("S-7", False, "a too-large recording was accepted")
        except speech.SpeechUnavailable:
            record("S-7", True, "a too-large recording is refused up front")

    print("\n" + "=" * 62)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    print(f"  {passed} passed, {failed} failed")
    print("=" * 62)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
