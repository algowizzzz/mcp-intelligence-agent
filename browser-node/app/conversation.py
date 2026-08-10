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

from urllib.parse import urlparse

from playwright.async_api import Error as PWError, TimeoutError as PWTimeout

from . import assistant

# How many actions one instruction may take before the assistant stops and
# reports back. Lower than a one-shot task's budget on purpose: in a conversation
# the human is right there, and coming back to ask beats grinding on.
STEPS_PER_TURN = 12

# Sessions are dropped after this long untouched, so a forgotten tab does not sit
# on someone's machine for ever holding a logged-in page.
IDLE_SECONDS = 30 * 60


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


class Session:
    """One conversation, one browser tab, kept between messages."""

    def __init__(self, chat_id: str, planner: Any, known: Optional[List[Dict]] = None):
        self.id = chat_id
        self.planner = planner
        # Systems this org already works with: automation entry URLs and saved
        # sign-ins. Navigating to one of these is grounded in our own data rather
        # than in the model's recollection of what a company's address might be.
        self.known: List[Dict[str, Any]] = known or []
        self.pending: Optional[Dict[str, Any]] = None   # a URL awaiting a yes
        self.visited: List[str] = []
        self.page = None
        self.history: List[str] = []          # what the assistant has done
        self.messages: List[Dict[str, Any]] = []   # what the user sees
        self.busy = False
        # What it is doing RIGHT NOW, in words a person would use. A turn takes
        # half a minute and the page polls while it runs; without this the only
        # honest thing it can show for that half minute is a spinner, and a
        # spinner is where people reach for reload.
        self.doing = ""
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


async def start(pool, planner: Any, url: str = "",
                known: Optional[List[Dict[str, Any]]] = None) -> Session:
    _reap()
    session = Session("chat_" + uuid.uuid4().hex[:10], planner, known)
    context = await pool.context()
    session.page = await context.new_page()
    await session.page.add_init_script(assistant.DIALOG_JS)
    if url:
        await session.page.goto(url, wait_until="domcontentloaded", timeout=25_000)
        session.say("assistant", f"Opened {url}. Tell me what you'd like me to do.")
    else:
        # No starting page, on purpose. "Enter a URL first" is our plumbing showing
        # through: nobody thinks "I need an entry point", they think "log into
        # billing and find the March invoices". Say what we know about instead.
        systems = ", ".join(k["name"] for k in session.known[:6])
        session.say("assistant",
                    "Tell me what you need — I can open a site, sign in with a "
                    "saved login, fill a form, or read something back."
                    + (f" I already know about: {systems}." if systems else ""))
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


def _justified(session: Session, url: str, message: str) -> str:
    """Why we are allowed to open this address without asking. '' means ask.

    An agent that invents destinations is a phishing vector with extra steps: say
    "log into my bank", let it pick a plausible-but-wrong domain, and the person
    types their password into it BECAUSE OUR PRODUCT TOOK THEM THERE. Confidently
    wrong is far more dangerous here than uncertain, so navigation is justified
    only three ways, and everything else stops for a yes.
    """
    host = _host(url)
    if not host:
        return ""
    # 1. The person named it themselves — by full address OR by the name anyone
    #    would actually use. Requiring "google.com" when they said "Google" made
    #    the gate fire on the most ordinary request there is, which teaches people
    #    to click through confirmations without reading them. A gate that cries
    #    wolf is worse than no gate.
    said = message.lower().replace("www.", "")
    if host in said:
        return "you asked for it by name"
    label = host.split(".")[0]
    if len(label) > 2 and label in said:
        return f"you asked for {label} by name"
    # 2. We already work with it — an automation's entry URL or a saved sign-in.
    for entry in session.known:
        if host == _host(entry.get("url", "")) or host == (entry.get("site") or "").lower():
            return f"it's the address we hold for {entry.get('name') or host}"
    # 3. Somewhere we have already been in this conversation.
    if any(host == _host(u) for u in session.visited):
        return "you are already working on that site"
    return ""


def _doing(verb: str, action: Dict[str, Any], snapshot: Dict[str, Any]) -> str:
    """One line of plain English for the step about to run.

    Named off the snapshot rather than the ref, because "clicking element 12" is
    a fact about a number and tells the person watching nothing.
    """
    ref = action.get("ref")
    name = ""
    for element in snapshot.get("elements", []):
        if element.get("ref") == ref:
            name = str(element.get("name") or element.get("field_name") or "")[:44]
            break
    named = f" \u201c{name}\u201d" if name else ""
    if verb == "goto":
        return f"Opening {_host(action.get('url', '')) or 'the page'}\u2026"
    if verb == "click":
        return f"Clicking{named or ' something on the page'}\u2026"
    if verb == "type":
        return f"Typing into{named or ' the form'}\u2026"
    if verb == "select":
        return f"Choosing an option in{named or ' the form'}\u2026"
    if verb == "press":
        return f"Pressing {action.get('key') or 'Enter'}\u2026"
    if verb == "read":
        return "Reading the page\u2026"
    if verb == "wait":
        return "Waiting for the page\u2026"
    return "Working\u2026"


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

        # A yes releases the address we proposed last turn. Anything else drops
        # it — silence must not be taken for consent.
        if session.pending:
            proposed = session.pending
            session.pending = None
            if message.strip().lower() in {
                    "y", "yes", "yep", "yeah", "ok", "okay", "go", "go ahead",
                    "do it", "open it", "sure", "please", "confirm"}:
                await session.page.goto(proposed["url"], wait_until="domcontentloaded",
                                        timeout=25_000)
                session.visited.append(proposed["url"])
                session.say("assistant", f"Opened {proposed['url']}. What next?",
                            status="done", url=proposed["url"])
                return {"ok": True}

        # Everything said so far, so "click the other one" means something.
        history = list(session.history)
        # The rails from run_task were never ported here when conversations were
        # added, and it showed: a real session clicked the same covered element
        # FOURTEEN times across two turns, burning both budgets and telling the
        # person nothing. A loop that can act needs these, whatever shape it is.
        attempts: Dict[str, int] = {}
        done_well: set = set()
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
                f"conversation and they will tell you the next thing.\n"
                f"Write like a person: never mention refs, element numbers or "
                f"field ids — those are our plumbing and mean nothing to them.\n"
                f"If SEVERAL things on the page could be what they meant, do not "
                f"pick one — finish with `ask` and name the choices. Guessing at a "
                f"real system is how the wrong record gets touched; a short "
                f"question costs seconds.")
            action = await session.planner.next_action(instruction, snapshot, history)
            verb = action.get("action")

            if verb in ("done", "stuck", "ask"):
                answer = action.get("note", "").strip() or (
                    "Done." if verb == "done"
                    else "What would you like me to do?" if verb == "ask"
                    else "I couldn't work that out.")
                session.say("assistant", answer, steps=steps, status=verb,
                            url=snapshot.get("url", ""))
                session.history = history[-40:]
                return {"ok": verb in ("done", "ask")}

            if verb == "goto":
                target = action.get("url", "")
                why = _justified(session, target, message)
                if not why:
                    session.pending = {"url": target}
                    session.say(
                        "assistant",
                        f"I think you mean {target} — shall I open it? "
                        f"(Say yes, or give me the address you want.)",
                        steps=steps, status="confirm", url=target)
                    session.history = history[-40:]
                    return {"ok": False}
                session.visited.append(target)

            signature = f"{verb}:{action.get('ref')}"

            # Something that already worked is not repeated — that is how an agent
            # submits a form twice.
            if signature in done_well and verb in ("click", "select", "goto"):
                history.append(f"refused: {signature} already worked — read the page")
                steps.append({"step": step, "action": verb, "ref": action.get("ref"),
                              "result": "refused: that already worked"})
                continue

            # And something that has failed the same way three times will fail a
            # fourth. Stop and hand back, with what is actually in the way.
            attempts[signature] = attempts.get(signature, 0) + 1
            if attempts[signature] > 3:
                # Say what actually went wrong. Matching only "refused"/"could
                # not" missed every result that starts with "failed:", and the
                # person got "it keeps failing" with no hint of what — which is
                # the one sentence that would have let them help.
                last = next((str(s2.get("result", "")) for s2 in reversed(steps)
                             if str(s2.get("result", "")).startswith(
                                 ("refused", "failed"))
                             or "could not" in str(s2.get("result", ""))), "")
                session.history = history[-40:]
                session.say("assistant",
                            "I keep trying the same thing and it keeps failing, so "
                            "I've stopped rather than keep going. "
                            + (f"The problem: {last[:180]} " if last else "")
                            + "Tell me what to try instead.",
                            steps=steps, status="stuck",
                            url=session.page.url if session.page else "")
                return {"ok": False}

            entry = {"step": step, "action": verb, "ref": action.get("ref")}
            session.doing = _doing(verb, action, snapshot)
            try:
                entry["result"] = await assistant._perform(
                    session.page, action, snapshot.get("_frame_of"), snapshot)
            except (PWTimeout, PWError) as exc:
                entry["result"] = f"failed: {str(exc).splitlines()[0][:160]}"
            if not str(entry["result"]).startswith(("failed", "refused")):
                done_well.add(signature)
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
        session.doing = ""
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
