"""Short, actionable request errors for MCP, with local startup details removed."""

from pydantic import ValidationError

from hearth.config import PolicyError
from hearth.daemon.lifecycle import DaemonBusy, DaemonUnavailable, SessionOutdated
from hearth.tools.service_errors import incomplete_request


def reason(exc: Exception) -> str:
    if isinstance(exc, PolicyError) or (
        isinstance(exc, ValidationError)
        and any(
            isinstance(error.get("ctx", {}).get("error"), PolicyError)
            for error in exc.errors(include_input=False)
        )
    ):
        return "Policy configuration could not be loaded. Check the local policy files."
    if isinstance(exc, SessionOutdated):
        return str(exc)
    if isinstance(exc, DaemonBusy):
        return "The local daemon is running, but its health reply timed out."
    if isinstance(exc, DaemonUnavailable):
        return "Local daemon is unavailable. Check hearth daemon status and local daemon logs."
    detail = (
        "; ".join(str(error["msg"]) for error in exc.errors(include_input=False))
        if isinstance(exc, ValidationError)
        else str(exc)
    )
    return " ".join(detail.split())


def could_not_complete(exc: Exception) -> str:
    return incomplete_request(reason(exc))


def output_refusal(exc: Exception) -> str:
    return (
        f"Hearth refused this request: {reason(exc)}\n"
        "Allowed output: non-hidden paths inside the client's working directory, "
        "system temporary directories, $HEARTH_HOME/out, or configured extra roots. "
        "Saved documents require .md, .markdown, .txt, or .json. "
        "MCP cannot overwrite existing files. Choose a new output path and try again."
    )
