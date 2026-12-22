"""Provide one seat-scoped helper per trusted D scenario step."""


def guard(step):
    """Keep old scenarios valid and leave the XP2 wire prefix to d_session."""
    actor = step.get("actor")
    if actor is not None and (type(actor) is not int or not 0 <= actor < 8):
        raise ValueError("Expected a numeric action seat")
    code = step["code"]
    if not isinstance(code, str) or not code.strip() or "\0" in code or code.startswith("\x1b"):
        raise ValueError("Expected Lua action source")
    if code.lstrip().startswith(("--wire", "--lab-", "--d-checkpoint")):
        raise ValueError("Reserved wire directive")
    seat = "nil" if actor is None else str(actor)
    return dict(step, code=f"local Test = DScenarioActions({seat})\n{code}")
