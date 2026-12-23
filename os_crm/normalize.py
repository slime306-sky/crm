"""Lenient input fallbacks.

Clients (web, mobile, OMS) do not always send codes exactly as stored: ``source`` instead of
``SOURCE``, ``completed`` instead of ``COMPLETED``, ``"Offer Sent"`` instead of ``OFR``. Every
stored code is upper case, so incoming codes are folded to that canonical form here, once,
before validation, rather than rejecting the request.
"""

import re
from typing import Any

_SPACES = re.compile(r"\s+")


def normalize_code(value: Any) -> Any:
    """Trim, collapse inner whitespace and upper-case a code. Non-strings pass through."""
    if not isinstance(value, str):
        return value
    return _SPACES.sub(" ", value).strip().upper()


def _key(value: str) -> str:
    """Comparison key: upper case, with spaces, dashes, dots and slashes as underscores."""
    return re.sub(r"[\s\-./]+", "_", value.strip()).upper().strip("_")


# --- lookup groups -----------------------------------------------------------------------

_GROUP_ALIASES = {
    "FOLLOWUP": "FOLLOWUP_ACTION",
    "FOLLOW_UP": "FOLLOWUP_ACTION",
    "FOLLOW_UP_ACTION": "FOLLOWUP_ACTION",
    "FOLLOWUP_ACTIONS": "FOLLOWUP_ACTION",
    "FOLLOW_UP_ACTIONS": "FOLLOWUP_ACTION",
    "APPLICATION": "APPLICATION_TYPE",
    "APP_TYPE": "APPLICATION_TYPE",
    "APPLICATION_TYPES": "APPLICATION_TYPE",
    "CLOSE_REASONS": "CLOSE_REASON",
    "CLOSING_REASON": "CLOSE_REASON",
    "REASON": "CLOSE_REASON",
    "REASONS": "CLOSE_REASON",
    "LEAD_SOURCE": "SOURCE",
    "CATEGORIES": "CATEGORY",
    "ACTIVITIES": "ACTIVITY",
    "ACTIVITY_TYPE": "ACTIVITY",
    "RESPONSES": "RESPONSE",
    "LOCATIONS": "LOCATION",
}


def normalize_group(value: str, known: tuple[str, ...]) -> str | None:
    """Map ``source``, ``sources``, ``follow-up-action`` ... to a known group, else ``None``."""
    key = _key(value)
    if key in known:
        return key
    if key in _GROUP_ALIASES:
        return _GROUP_ALIASES[key]
    if key.endswith("S") and key[:-1] in known:  # plural: sources, units, channels, types
        return key[:-1]
    return None


# --- stages and outcomes -----------------------------------------------------------------

_STAGE_ALIASES = {
    "IM": "I&M",
    "I_M": "I&M",
    "I_AND_M": "I&M",
    "INTRODUCTION_&_MEETING": "I&M",
    "INTRODUCTION_AND_MEETING": "I&M",
    "UNDER_COLD_CALLING": "UCC",
    "COLD_CALLING": "UCC",
    "UNDER_FOLLOWING_FOR_APPOINTMENT": "UFA",
    "FOLLOWING_FOR_INQUIRY": "FFI",
    "OFFER_SENT": "OFR",
    "OFFER": "OFR",
    "FOLLOWING_FOR_ORDER": "FFO",
    "UNDER_NAGOTIATION": "UNG",
    "UNDER_NEGOTIATION": "UNG",
    "NEGOTIATION": "UNG",
}

_OUTCOME_ALIASES = {
    "CONFIRMED": "CFM",
    "CONFIRM": "CFM",
    "WON": "CFM",
    "ORDER": "CFM",
    "LOST": "LOS",
    "LOSS": "LOS",
    "CANCELLED": "CNL",
    "CANCELED": "CNL",
    "CANCEL": "CNL",
}


def normalize_stage(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    code = normalize_code(value)
    return _STAGE_ALIASES.get(_key(value), code)


def normalize_outcome(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    code = normalize_code(value)
    return _OUTCOME_ALIASES.get(_key(value), code)


# --- other fallbacks ---------------------------------------------------------------------

_DECISIONS = {
    "APPROVE": "approve",
    "APPROVED": "approve",
    "ACCEPT": "approve",
    "YES": "approve",
    "REJECT": "reject",
    "REJECTED": "reject",
    "DENY": "reject",
    "NO": "reject",
}


def normalize_decision(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return _DECISIONS.get(_key(value), value)


_TRUE = {"TRUE", "YES", "Y", "1", "ON", "DONE"}


def truthy(value: Any) -> bool:
    """Evidence flags: accept ``true``, ``"true"``, ``"yes"``, ``1`` from loose clients."""
    if value is True:
        return True
    if isinstance(value, int) and not isinstance(value, bool):
        return value == 1
    if isinstance(value, str):
        return value.strip().upper() in _TRUE
    return False


_PHASE_ALIASES = {
    "NEW": "CREATE",
    "CREATED": "CREATE",
    "INVESTIGATION": "PROBLEM",
    "RESOLUTION": "SOLUTION",
    "SOLVED": "SOLUTION",
    "AWAITING_FEEDBACK": "FEEDBACK",
}


def normalize_phase(value: Any) -> Any:
    """``problem`` → ``PROBLEM``; a few friendly aliases (``investigation`` → ``PROBLEM``)."""
    if not isinstance(value, str):
        return value
    return _PHASE_ALIASES.get(_key(value), normalize_code(value))
