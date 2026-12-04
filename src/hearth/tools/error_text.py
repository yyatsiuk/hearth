"""Agent-facing text shared by the stdio entry point and the daemon error renderer.

A pre-update session can already hold tools.service_errors when it first imports the
installed lifecycle or renderer. Keep their new shared text in its own module.
"""

SESSION_OUTDATED = (
    "hearth was updated while this session was open, and this session's hearth "
    "server could not follow the update. Reconnect hearth in this session, or "
    "start a new session."
)


def incomplete_request(reason: str) -> str:
    return f"Hearth could not complete this request: {reason}"
