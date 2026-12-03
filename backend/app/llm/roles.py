from enum import StrEnum


class LLMRole(StrEnum):
    classify = "classify"
    reason = "reason"
    specialist = "specialist"
    verify = "verify"
    summarize = "summarize"
    judge = "judge"
