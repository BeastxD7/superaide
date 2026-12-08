"""Prices and dates are never the model's to state (ADR 0017 decision 2). A reply that quotes a price, a duration
or a date is refused here and replaced by code-written text. Deliberately blunt: a refused good reply costs one
re-ask, a let-through price is a commitment the business never made."""

from __future__ import annotations

import re

MONTHS = (
    "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july|august|"
    "september|october|november|december"
)
DAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight|today"
_PATTERNS = [
    r"[$€£₹¥]\s*\d",  # a currency symbol and a number
    r"\b\d[\d,.]*\s*(k|m)?\s*(usd|eur|gbp|inr|rs|dollars?|euros?|pounds?|rupees?|bucks)\b",
    r"\b(price|prices|pricing|priced|quote|quoted|quotation|fee|fees|cost|costs|rate card|invoice)\b",
    r"\b\d+(\.\d+)?\s*(-|to)?\s*\d*\s*(hours?|days?|weeks?|months?|years?|sprints?|business days)\b",
    r"\b(a|one|two|three|four|five|six|seven|eight|nine|ten|few|couple of)\s+(days?|weeks?|months?|years?)\b",
    r"\b\d{4}-\d{2}-\d{2}\b",
    r"\b\d{1,2}/\d{1,2}(/\d{2,4})?\b",
    rf"\b({MONTHS})\.?\s+\d{{1,2}}\b",
    rf"\b\d{{1,2}}(st|nd|rd|th)?\s+(of\s+)?({MONTHS})\b",
    rf"\b({MONTHS})\s+(of\s+)?\d{{4}}\b",
    r"\bq[1-4]\b",
    rf"\b(by|before|until|on)\s+(the\s+)?(end of\s+)?(next\s+|this\s+)?({DAYS}|week|month|year|quarter)\b",
    r"\b(deliver(ed|y)?|ready|done|launch(ed)?|live|finished|complete[d]?)\s+(by|in|within|on)\b",
    r"\bfixed[- ]price\b",
    r"\bfree of charge\b",
]
_RE = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE)

REFUSED = (
    "I can't give prices, durations or dates: those only come from a reviewed estimate after your requirements are "
    "signed off, and I won't guess. Let's carry on with the requirements. {question}"
)


def states_price_or_date(text: str) -> bool:
    return _RE.search(text) is not None
