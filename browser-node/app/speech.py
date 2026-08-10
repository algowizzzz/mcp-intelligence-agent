"""Speech to text, entirely on this machine.

whisper.cpp with the 31 MB `tiny.en` model. No API key, no network call, no
account — the audio never leaves the laptop it was spoken on.

**Why this lives in browser-node and not the platform.** Same rule as the chat
transcript: browser-node runs on the user's own machine, the platform is the
shared service that deliberately holds nothing. Somebody dictating "log into
billing, the password is..." is not a hypothetical — it is the first thing
people try — and audio of a password is a password. It goes to 127.0.0.1 and
stops there.

**Why whisper and not Vosk**, which is a similar size and streams: punctuation.
The dictation here is instructions like "Fill in the booking form: Nadia Rahman,
020-7946077, 2026-11-24, pay by card". Vosk returns that lowercase, unpunctuated
and with the digits spelled out as words, which takes longer to repair than to
type. Whisper gets the commas and the numerals right, and that is the whole job.

The model path is an env var, so moving to `base.en` for better accents is a
config change and not a code change.
"""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import shutil
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger("browser-node.speech")

STT_DIR = Path(__file__).resolve().parent.parent / "stt"

# Sixty seconds of speech is a long instruction. The cap is here so a stuck
# recorder cannot hand us a hundred megabytes and a two-minute transcription.
MAX_AUDIO_BYTES = 12 * 1024 * 1024
MAX_SECONDS = 90


class SpeechUnavailable(RuntimeError):
    """No usable binary or model — say so plainly rather than half-working."""


def _binary() -> Optional[Path]:
    """The whisper build for this machine.

    Both are committed: the Windows one is the official release build, because
    that is the deployment target and a locked-down server will not be
    downloading anything. macOS has no official build, so it is compiled here.
    """
    override = os.getenv("WHISPER_BIN")
    if override:
        found = Path(override)
        return found if found.exists() else None

    system, machine = platform.system(), platform.machine().lower()
    if system == "Darwin":
        folder = "darwin-arm64" if machine in ("arm64", "aarch64") else "darwin-x64"
        name = "whisper-cli"
    elif system == "Windows":
        folder, name = "win-x64", "whisper-cli.exe"
    else:
        folder, name = "linux-x64", "whisper-cli"

    local = STT_DIR / "bin" / folder / name
    if local.exists():
        return local
    # A whisper-cli already on PATH is just as good, and is how somebody who
    # brew-installed it would expect this to behave.
    found = shutil.which("whisper-cli") or shutil.which("whisper")
    return Path(found) if found else None


def _model() -> Optional[Path]:
    override = os.getenv("WHISPER_MODEL")
    if override:
        found = Path(override)
        return found if found.exists() else None
    for candidate in sorted((STT_DIR / "models").glob("ggml-*.bin")):
        return candidate
    return None


def status() -> dict:
    """What the UI needs to decide whether to offer a microphone at all.

    A mic button that fails when pressed is worse than no mic button.
    """
    binary, model = _binary(), _model()
    return {
        "available": bool(binary and model and shutil.which("ffmpeg")),
        "model": model.name if model else "",
        "binary": str(binary) if binary else "",
        "ffmpeg": bool(shutil.which("ffmpeg")),
    }


async def _run(argv: list, timeout: float) -> tuple:
    process = await asyncio.create_subprocess_exec(
        *[str(a) for a in argv],
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        raise SpeechUnavailable("transcription took too long and was stopped")
    return process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def transcribe(audio: bytes, suffix: str = ".webm") -> str:
    """Spoken audio in, text out. Raises SpeechUnavailable if it cannot.

    The browser records webm/opus because that is what MediaRecorder gives you;
    whisper wants 16 kHz mono PCM. ffmpeg is the bridge, and it was already a
    dependency of this machine.
    """
    binary, model = _binary(), _model()
    if not binary or not model:
        raise SpeechUnavailable(
            "Speech to text isn't set up on this machine — the whisper model or "
            "binary is missing from browser-node/stt/.")
    if not shutil.which("ffmpeg"):
        raise SpeechUnavailable("ffmpeg is needed to convert the recording and isn't installed.")
    if not audio:
        raise SpeechUnavailable(
            "I didn't hear anything — press Speak, say your sentence, then press "
            "Stop.")
    if len(audio) < 1200:
        # MediaRecorder emits a header-only blob if it is stopped before the
        # first chunk lands, which happens if you tap Speak and Stop quickly, or
        # stop while the permission prompt is still up. ffmpeg's complaint about
        # that is unreadable; this is not.
        raise SpeechUnavailable(
            "That recording was too short to make out — hold on a moment after "
            "pressing Speak, then talk.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise SpeechUnavailable("that recording is too long — keep it under a minute or so")

    with tempfile.TemporaryDirectory(prefix="stt-") as work:
        raw = Path(work) / f"in{suffix}"
        wav = Path(work) / "in.wav"
        raw.write_bytes(audio)

        code, _, err = await _run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(raw),
             "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
             "-t", str(MAX_SECONDS), str(wav)], timeout=60)
        if code != 0 or not wav.exists():
            # Log the REASON, never the words. The first live failure of this
            # feature produced a bare "503" in the access log and nothing else,
            # which left no way to tell a short recording from a broken codec.
            detail = err.strip().splitlines()[-1][:120] if err.strip() else "no detail"
            logger.warning("transcribe: ffmpeg failed on %d bytes — %s",
                           len(audio), detail)
            raise SpeechUnavailable(f"could not read that recording ({detail[:90]})")

        # -nt drops timestamps: we want a sentence to put in a text box, not a
        # subtitle file. -np drops the progress spinner from stdout.
        code, out, err = await _run(
            [binary, "-m", str(model), "-f", str(wav), "-nt", "-np",
             "-t", str(max(2, (os.cpu_count() or 4) - 2))], timeout=120)
        if code != 0:
            detail = err.strip().splitlines()[-1][:120] if err.strip() else "no detail"
            logger.warning("transcribe: whisper failed on %d bytes — %s",
                           len(audio), detail)
            raise SpeechUnavailable(f"transcription failed ({detail[:90]})")

    return _tidy(out)


def _tidy(raw: str) -> str:
    """whisper's own noise, removed.

    Silence makes it emit bracketed markers — [BLANK_AUDIO], (upbeat music) —
    and dropping those into somebody's message box as if they had said it is
    worse than returning nothing.
    """
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(("[", "(")) and line.endswith(("]", ")")):
            continue
        lines.append(line)
    text = " ".join(lines).strip()

    # Whisper hallucinates on silence, and always the same handful of phrases —
    # they are the commonest captions in its training data. Recording a moment of
    # room tone reliably produces "you", which then appears in the message box as
    # though it had been said. Dropping them only when they are the ENTIRE
    # transcript is safe: nobody dictates a lone "you", and if they did, retyping
    # it costs one keystroke, whereas a phantom word in an instruction to a system
    # of record costs rather more.
    if text.strip(" .!?,").lower() in _SILENCE_GHOSTS:
        return ""
    return text


_SILENCE_GHOSTS = {
    "you", "thank you", "thanks for watching", "thanks for watching!",
    "bye", "goodbye", "the end", "so", "um", "uh", "yeah",
}


async def warm() -> bool:
    """Run half a second of silence through whisper so the first real sentence
    is fast.

    Measured on an M-series Mac: 18.1s for the first transcription after a boot,
    then 0.5s, 0.4s, 0.5s. The whole of that first cost is Metal compiling its
    shaders, and it is paid once. Paying it here means nobody's first attempt at
    dictation looks like a hang.

    Failure is not worth reporting. If speech is not set up, `status()` already
    says so and the UI simply does not offer a microphone.
    """
    if not status()["available"]:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="stt-warm-") as work:
            wav = Path(work) / "silence.wav"
            code, _, _ = await _run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
                 "-i", "anullsrc=r=16000:cl=mono", "-t", "0.5", str(wav)], timeout=30)
            if code != 0:
                return False
            await _run([_binary(), "-m", _model(), "-f", str(wav), "-nt", "-np"],
                       timeout=180)
        return True
    except Exception:                                            # noqa: BLE001
        return False
