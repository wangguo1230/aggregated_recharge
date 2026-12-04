"""号码统计口径：独立于 HTTP、供应商和数据库。"""

ROUND_SECONDS = 120
EVALUATED_OUTCOMES = ("code", "sms", "timeout")
TERMINAL_OUTCOMES = (*EVALUATED_OUTCOMES, "error", "cancelled")


def observation_outcome(*, has_sms: bool, has_code: bool, is_new: bool, error_code: str = "") -> str:
    if error_code:
        return "error"
    if not has_sms or not has_code or not is_new:
        return "pending"
    return "code"


ERROR_CATEGORIES = {
    "expired": ("SUPPLIER_EXPIRED",),
    "invalid": ("SUPPLIER_INVALID", "SUPPLIER_UNAUTHORIZED"),
    "unavailable": ("SUPPLIER_UNAVAILABLE",),
    "bad_response": ("SUPPLIER_BAD_RESPONSE",),
    "other": (),
}


def success_rate(code_rounds: int, evaluated_rounds: int) -> float | None:
    """无有效样本用 None，不伪装成 0% 或 100%。"""
    return float(round(code_rounds * 100 / evaluated_rounds, 1)) if evaluated_rounds else None
