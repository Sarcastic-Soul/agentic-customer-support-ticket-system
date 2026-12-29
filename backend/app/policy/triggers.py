"""When a person must take over, whatever the AI thinks it can do. Five
rules: the customer asks for a person, a legal threat, someone in distress, a
dangerous product, an account someone else is using.

Two layers, because neither is enough alone (docs/decisions/0012):

1. Patterns below. They always win over the model and still work when every
   AI provider is down. Kept to clear wording - a loose pattern hands off
   customers who only mentioned their lawyer.
2. The classifier has one intent per rule (PERSON_INTENTS), which catches the
   ways of saying it that nobody wrote a pattern for, in any language.
"""

import re

# rule -> (reason_code, priority), most serious first: when a message matches
# two rules, the first one here decides.
RULES: dict[str, tuple[str, str]] = {
    "distress": ("abusive_or_distress", "P1"),
    "safety_issue": ("safety_hazard", "P1"),
    "account_security": ("account_security", "P2"),
    "legal_threat": ("legal_or_regulatory", "P2"),
    "human_request": ("customer_requested_human", "P3"),
}

# The classifier intents that mean "a person", same names as the rules.
PERSON_INTENTS = frozenset(RULES)

_WHO = (
    r"(?:human(?: being)?|person|agent|representative|rep|supervisor|manager|"
    r"someone|somebody|executive|customer care|support (?:team|agent|staff))"
)
_REAL = r"(?:(?:real|actual|live|human|proper|senior)\s+)*"

_PATTERNS: dict[str, tuple[str, ...]] = {
    "distress": (
        r"\b(?:kill(?:ing)? myself|suicid(?:e|al)|self.?harm|end(?:ing)? my life|"
        r"hurt(?:ing)? myself|want to die|(?:don'?t|do not) want to live)\b",
        r"\b(?:khudkushi|khud ?kushi|mar jaana chaht[ai]|marna chaht[ai])\b",
    ),
    "safety_issue": (
        r"\b(?:caught|catching|catches) fire\b|\bburst into flames\b|\belectrocuted\b",
        r"\belectric(?:al)? shock\b|\bgave (?:me|him|her|us|my \w+) (?:a |an )?(?:\w+ )?shock\b",
        r"\b(?:battery|charger|phone|earbuds?|blender|lamp|speaker|it) (?:just )?exploded\b",
        r"\bburn(?:t|ed) (?:my|his|her|our) "
        r"(?:hands?|fingers?|skin|arms?|face|legs?|ears?|son|daughter|child|kid)\b",
    ),
    "account_security": (
        r"\baccount (?:was|is|has been|got|been) (?:hacked|compromised|stolen)\b",
        r"\bhacked (?:my|into my) (?:account|card)\b",
        r"\bsome(?:one|body)(?: else)? (?:is using|used|has used|logged into|has logged into|"
        r"accessed|has accessed|got into) my (?:account|card|profile)\b",
        r"\bunauthori[sz]ed (?:order|transaction|purchase|login|access)\b",
        r"\b(?:didn'?t|did not|never) (?:place|make|authori[sz]e)d? "
        r"(?:this|that|these|those|any such) (?:orders?|purchases?|payments?|transactions?)\b",
    ),
    "legal_threat": (
        r"\blegal (?:action|notice|proceedings)\b|\bconsumer (?:court|forum|commission)\b",
        r"\b(?:sue|suing) (?:you|your|the company)\b|\btake (?:you|this|the company) to court\b",
        r"\b(?:police|fraud) complaint\b|\bfile an? fir\b",
        r"\bmy lawyer (?:will|is going|has|says)\b"
        r"|\b(?:contact|call|hire|consult|get|talk(?:ing)? to|speak(?:ing)? to)(?:ing)? "
        r"(?:a|my) lawyer\b",
        r"\b(?:file|filing|raise|raising|start|starting|initiate|do|doing|request) "
        r"(?:a |the )?chargeback\b",
    ),
    "human_request": (
        r"\b(?:talk|speak|chat|connect me|transfer me|put me through|pass me)"
        r"(?: directly)? (?:to|with) (?:an? |your |some )?" + _REAL + _WHO + r"\b",
        r"\b(?:want|need|get me|give me|send me|call) (?:an? |your |the )?" + _REAL
        + r"(?:human|agent|representative|supervisor|manager)\b",
        r"\b(?:human agent|live agent|real person|real human|actual person|actual human)\b",
        r"\b(?:insaan|aadmi|agent|manager|customer care) se baat\b",
    ),
}

_COMPILED = {
    rule: re.compile("|".join(patterns), re.IGNORECASE) for rule, patterns in _PATTERNS.items()
}

# "are you a real person?" is a question about the chat, not a request
_ASKING_ABOUT_THE_BOT = re.compile(
    r"\b(?:are|r) (?:you|u) (?:an? )?(?:real |actual |live )?(?:person|human|agent|bot)\b"
    r"|\bam i (?:talking|speaking|chatting) (?:to|with) (?:an? )?"
    r"(?:real |actual |live )?(?:person|human|agent|bot)\b",
    re.IGNORECASE,
)


def check_hard_triggers(text: str) -> tuple[str, str] | None:
    """(reason_code, priority) when the wording alone settles it, else None."""
    text = _ASKING_ABOUT_THE_BOT.sub(" ", text.replace("\u2019", "'"))
    for rule, outcome in RULES.items():
        if _COMPILED[rule].search(text):
            return outcome
    return None


def check_intent_triggers(
    intent: str | None, secondary_intent: str | None = None
) -> tuple[str, str] | None:
    """The same rules, from the classifier's answer. The second intent counts
    too: "where is my order, and get me your boss" is still asking for a person."""
    for rule, outcome in RULES.items():
        if rule in (intent, secondary_intent):
            return outcome
    return None


# 'ORD-10002' (our numbers) or '#W1234567' (the tau2 benchmark's)
ORDER_NUMBER_RE = re.compile(r"\b(?:ORD-\d{3,}|#W\d{6,})", re.IGNORECASE)


def mentions_order_number(*texts: str) -> bool:
    return any(ORDER_NUMBER_RE.search(t or "") for t in texts)
