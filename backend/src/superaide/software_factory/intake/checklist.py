"""The fixed intake checklist (ADR 0017 decision 2). Which items exist, what counts as covered and when the
conversation may end are decided here, in code. The model never adds, removes or closes an item."""

from __future__ import annotations

from dataclasses import dataclass

MAX_CLIENT_TURNS = 40  # client messages per project; the cap is enforced in code before any model call
MAX_TEXT = 4000  # characters in one client message
MIN_REASON = 3  # characters of reason a "not applicable" needs
MIN_QUOTE = 3


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    question: str  # code-written, used to open the chat and whenever the model's own text is refused


ITEMS: tuple[Item, ...] = (
    Item("users", "Users", "Who will use this, and who decides what it must do?"),
    Item("flows", "Main flows", "Walk me through the main things a user needs to do, step by step."),
    Item("data", "Data", "What information does it need to keep or show, and where does that information live today?"),
    Item("integrations", "Integrations", "Which other tools or systems does it need to connect to, if any?"),
    Item("branding", "Branding", "Is there a name, logo, colours or a tone of voice it should follow?"),
    Item(
        "nonfunctional",
        "Non-functional needs",
        "How many people will use it, how fast and available must it be, and are there security or "
        "accessibility needs?",
    ),
    Item(
        "constraints",
        "Constraints",
        "Are there limits I should know about, such as technology, legal or hosting rules?",
    ),
    Item("success", "Success measures", "How will you know it worked? What would you measure?"),
)
KEYS = tuple(i.key for i in ITEMS)
BY_KEY = {i.key: i for i in ITEMS}

ANSWERED = "answered"
NOT_APPLICABLE = "not_applicable"
OPEN = "open"
STATUSES = (ANSWERED, NOT_APPLICABLE)

GREETING = (
    "Hi, I'm the business analyst. I'm an AI assistant and I will ask about your project, one topic at a time. "
    "I can't give prices or dates: those only come later from a reviewed estimate. {question}"
)
NOTICE = "This is an AI business analyst. It never states prices or dates, and it cannot finish for you."
