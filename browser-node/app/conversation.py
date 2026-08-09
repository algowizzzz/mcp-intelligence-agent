"""
Interactive browser sessions — the conversational half of the assistant.

`assistant.run_task` is one-shot: a goal in, a verdict out, tab closed. That is
the wrong shape for the way people actually work a screen they do not know:

    "log in with these details"        → it logs in
    "what do you see?"                 → it tells you
    "open the invoices page"           → it navigates
    "enter these three values"         → it fills them
    "now click submit"                 → it submits

Each of those is a separate instruction against the SAME page, and the page has
to still be there when the next one arrives. So a conversation owns a tab and
keeps it, and each message runs the loop until that instruction is finished — not
until the whole job is.

WHERE THE CONVERSATION LIVES
----------------------------
Here, in browser-node, on the user's own machine. It is never written to the
platform database. That is deliberate and it is the point: people paste
credentials into chat boxes. "Here are my login details, go log in" is the first
thing anyone tries. If those messages were stored on the shared service, the
product's one real claim — we never see your passwords — would be false, and it
would be false in a database with a backup.

Sessions are in memory only and die with the process.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from playwright.async_api import Error as PWError, TimeoutError as PWTimeout

from . import assistant

# How many actions one instruction may take before the assistant stops and
# reports back. Lower than a one-shot task's budget on purpose: in a conversation
# the human is right there, and coming back to ask beats grinding on.
STEPS_PER_TURN = 12

# Sessions are dropped after this long untouched, so a forgotten tab does not sit
# on someone's machine for ever holding a logged-in page.
IDLE_SECONDS = 30 * 60


class Session:
    """One conversation, one browser tab, kept between messages."""

    def __init__(self, chat_id: str, planner: Any):
        self.id = chat_id
        self.planner = planner
        self.page = None
        self.history: List[str] = []          # what the assistant has done
        self.messages: List[Dict[str, Any]] = []   # what the user sees
        self.busy = False
        self.touched = time.time()

    def say(self, who: str, text: str, **extra: Any) -> Dict[str, Any]:
        entry = {"who": who, "text": text, "at": time.time(), **extra}
        self.messages.append(entry)
        self.touched = time.time()
        return entry


SESSIONS: Dict[str, Session] = {}


def _reap() -> None:
    """Drop idle sessions and close their tabs."""
    now = time.time()
    for chat_id, session in list(SESSIONS.items()):
        if now - session.touched > IDLE_SECONDS:
            SESSIONS.pop(chat_id, None)


async def start(pool, planner: Any, url: str = "") -> Session:
    _reap()
    session = Session("chat_" + uuid.uuid4().hex[:10], planner)
    context = await pool.context()
    session.page = await context.new_page()
    await session.page.add_init_script(assistant.DIALOG_JS)
    if url:
        await session.page.goto(url, wait_until="domcontentloaded", timeout=25_000)
        session.say("assistant", f"Opened {url}. Tell me what you'd like me to do.")
    else:
        session.say("assistant",
                    "Ready. Give me a page to open, or tell me what you need.")
    SESSIONS[session.id] = session
    return session


async def close(chat_id: str) -> bool:
    session = SESSIONS.pop(chat_id, None)
    if not session:
        return False
    try:
        if session.page and not session.page.is_closed():
            await session.page.close()
    except PWError:
        pass
    return True


async def send(session: Session, message: str) -> Dict[str, Any]:
    """Run one instruction against the live page, then stop and report.

    The loop is the same one `run_task` uses — snapshot, one model-chosen action,
    execute, repeat — but it ends on `done` or `stuck` **for this instruction**
    and leaves the tab exactly where it is, ready for the next thing you say.
    """
    session.busy = True
    session.say("you", message)
    steps: List[Dict[str, Any]] = []
    try:
        if session.page is None or session.page.is_closed():
            session.say("assistant",
                        "The browser tab was closed. Start a new conversation.")
            return {"ok": False}

        # Everything said so far, so "click the other one" means something.
        history = list(session.history)
        for step in range(1, STEPS_PER_TURN + 1):
            snapshot = await assistant._snapshot(session.page)
            for confirmed in snapshot.get("confirmations_accepted", []):
                note = f'confirmed the pop-up: "{confirmed}"'
                history.append(note)
                steps.append({"step": step, "action": "confirm", "result": note})

            # Frame it as a conversation turn, not a standalone goal. Without
            # this the model answered "what fields are there?" with "the user
            # wants to know what fields there are" — restating the instruction
            # as a status line instead of replying to a person.
            instruction = (
                f"The person you are helping said: \"{message}\"\n\n"
                f"If that is a QUESTION about the page, answer it: finish with "
                f"`done` and put the actual answer in your note — quote the text, "
                f"list the fields, give the number. Do not restate the question.\n"
                f"If it is an INSTRUCTION, carry it out, then finish with `done` "
                f"and say what you did. Do only what was asked — this is a "
                f"conversation and they will tell you the next thing.")
            action = await session.planner.next_action(instruction, snapshot, history)
            verb = action.get("action")

            if verb in ("done", "stuck"):
                answer = action.get("note", "").strip() or (
                    "Done." if verb == "done" else "I couldn't work that out.")
                session.say("assistant", answer, steps=steps, status=verb,
                            url=snapshot.get("url", ""))
                session.history = history[-40:]
                return {"ok": verb == "done"}

            entry = {"step": step, "action": verb, "ref": action.get("ref")}
            try:
                entry["result"] = await assistant._perform(
                    session.page, action, snapshot.get("_frame_of"), snapshot)
            except (PWTimeout, PWError) as exc:
                entry["result"] = f"failed: {str(exc).splitlines()[0][:160]}"
            history.append(entry["result"])
            steps.append(entry)

        # Out of budget for this instruction — report rather than grind on. The
        # person is right here; asking beats guessing.
        session.history = history[-40:]
        session.say("assistant",
                    f"I've done {STEPS_PER_TURN} things and haven't finished that. "
                    f"Here's where I got to — tell me what to do next.",
                    steps=steps, status="paused",
                    url=session.page.url if session.page else "")
        return {"ok": False}
    finally:
        session.busy = False
        session.touched = time.time()


async def look(session: Session) -> Dict[str, Any]:
    """What is on screen right now — for the panel beside the conversation."""
    if session.page is None or session.page.is_closed():
        return {"url": "", "title": "", "shot": ""}
    try:
        snapshot = await assistant._snapshot(session.page)
        shot = await assistant._capture(session.page, f"chat-{session.id}")
        return {"url": snapshot.get("url", ""), "title": snapshot.get("title", ""),
                "heading": snapshot.get("heading", ""), "shot": shot}
    except (PWError, PWTimeout):
        return {"url": "", "title": "", "shot": ""}
