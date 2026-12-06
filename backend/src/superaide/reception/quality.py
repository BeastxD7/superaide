"""Conversation quality for people Ava does not know (#482): code that checks what the model wrote and repairs it.

Nothing here reads or loosens identity, audience or approvals. It only looks at the words of the reply about to be
sent and at the earlier replies in the same chat, and swaps a bad reply for a fixed, public-safe sentence:

- a denial of memory while this chat has history ("I don't keep memories");
- a reply that repeats one already sent (word for word, or the same refusal in other words);
- a closing "thanks" after a message was taken gets a short, true goodbye instead of a fresh pitch.

The fixed sentences claim nothing about the owner (where they are, whether they saw anything) and never say a
message was passed on unless the caller says one was stored.
"""

from __future__ import annotations

import re

MEMORY_DENIAL = re.compile(
    r"\b(?:i\s+(?:do\s*n['o]?t|don't|do not|can'?t|cannot)\s+(?:keep|have|retain|store|hold|remember|recall)\b"
    r"[^.!?\n]{0,30}\b(?:memor(?:y|ies)|previous|past|earlier|before|conversations?|chats?)"
    r"|i\s+(?:have|keep)\s+no\s+memor(?:y|ies)"
    r"|(?:no|without)\s+memory\s+of\s+(?:you|our|this))",
    re.IGNORECASE,
)
REFUSAL = re.compile(r"\b(?:can(?:'|no)?t|cannot|not able to|unable to)\s+(?:share|say|tell|confirm|discuss)", re.I)
CONFUSION = re.compile(
    r"\b(?:forg[eo]t about me|still there|are you there|anyone there|hello\s*\?|what\?|huh|i don'?t understand|"
    r"that'?s not what i|you didn'?t answer|did you (?:get|see|read) (?:that|my)|not what i asked|confused)",
    re.IGNORECASE,
)
CLOSING = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|great|perfect|cool|alright|got it),? )?(?:ok(?:ay)?|thanks?(?: you| a lot| so much)?|"
    r"thank you(?: so much)?|cheers|great|perfect|cool|got it|"
    r"that'?s (?:all|it)|nothing else|no(?:pe)?,? (?:that'?s all|thanks)|bye|good ?bye|ok(?:ay)?,? thanks?|"
    r"ok(?:ay)?,? thank you|alright,? thanks?|thanks?,? bye)\W*$",
    re.IGNORECASE,
)

REPAIRS = (
    "Sorry about the confusion. I'm still here and I can see our chat above. I can answer from what's public, or "
    "take a message. Which would help?",
    "I'm here, and I have everything you've said in this chat. Tell me what you'd like, and I'll answer what I can "
    "or write it down.",
    "Let me try that again more plainly: I can share what's been made public, and I can take a message. What "
    "would you like to do?",
)
OWN_WORDS = (
    "Here is another way to put it: that's not something I can share, but I can answer other things from what's "
    "public, or take a message.",
    "I know that isn't the answer you wanted. What I can do is take a message, or tell you what's been made "
    "public. Which would you like?",
    "That part I can't help with. Anything else I can answer, or shall I take a message?",
)
GOODBYES = (
    "You're welcome. Your message is with them, and there's nothing more you need to do. Write any time.",
    "Glad to help. It's passed on, so you can leave it with me. Message again whenever you like.",
    "Take care. I've got everything you said, and you can write again at any time.",
)
GOODBYES_NO_MESSAGE = (
    "You're welcome. If you want to leave a message, just write it here any time.",
    "Glad to help. Write again whenever you like.",
)


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


def _words(text: str) -> set[str]:
    return {w for w in _norm(text).split() if len(w) > 2}


def similar(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def denies_memory(reply: str) -> bool:
    return bool(MEMORY_DENIAL.search(reply))


def repeats(reply: str, earlier: list[str]) -> bool:
    """The same reply again: word for word, inside an earlier one, or the same refusal in nearly the same words."""
    n = _norm(reply)
    for prev in earlier:
        p = _norm(prev)
        if not n or not p:
            continue
        if n == p or (len(n) > 25 and n in p):
            return True
        s = similar(reply, prev)
        if s >= 0.8 or (s >= 0.5 and REFUSAL.search(reply) and REFUSAL.search(prev)):
            return True
    return False


def is_closing(text: str) -> bool:
    return bool(CLOSING.match(text or ""))


def confused(text: str) -> bool:
    return bool(CONFUSION.search(text or ""))


def _pick(options: tuple[str, ...], earlier: list[str]) -> str:
    """The first sentence not already sent in this chat, so the repair itself never repeats."""
    for o in options:
        if not repeats(o, earlier):
            return o
    return options[len(earlier) % len(options)]


def guard(reply: str, *, said: str, earlier: list[str], has_history: bool) -> tuple[str, str | None]:
    """(reply to send, why it was replaced or None). `earlier` is what Ava already sent in this chat, newest
    first; `said` is what the person just wrote. Only the model's reply goes through here: code templates do not."""
    if has_history and denies_memory(reply):
        return _pick(REPAIRS, earlier), "memory_denial"
    if repeats(reply, earlier[:4]):
        return _pick(REPAIRS if confused(said) else OWN_WORDS, earlier), "repeat"
    return reply, None


def goodbye(*, earlier: list[str], message_taken: bool) -> str:
    return _pick(GOODBYES if message_taken else GOODBYES_NO_MESSAGE, earlier)
