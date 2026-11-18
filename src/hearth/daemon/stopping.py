"""When a running daemon stops for a client's request.

A client asks the daemon to stop before it starts a replacement. A client that was started
before an update keeps its old code, and can disagree with a healthy daemon about the
policy fingerprint for that reason alone: on 2026-11-18 each call of such a client stopped
the daemon for every session. So the daemon decides. It stops for the person, when it is
out of date itself, and for a client that runs the daemon's own code with another
configuration. Any other request is refused, and the daemon keeps serving.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hearth.policy_files import PolicyIdentity, policy_token

STOP_HEADER = "X-Hearth-Stop"
BUILD_HEADER = "X-Hearth-Build"
POLICY_HEADER = "X-Hearth-Policy"
IDENTITY_HEADER = "X-Hearth-Policy-Identity"
REFUSED_HEADER = "X-Hearth-Stop-Refused"
REFUSAL = (
    "This daemon runs the installed code and the current policy; the request came from a "
    "client with older code. Reconnect hearth in that session."
)


@dataclass(frozen=True, slots=True)
class Presented:
    """A policy fingerprint, and the code that computed it."""

    build: str
    policy_hash: str
    identity: str

    def headers(self) -> dict[str, str]:
        return {
            STOP_HEADER: "replace",
            BUILD_HEADER: self.build,
            POLICY_HEADER: self.policy_hash,
            IDENTITY_HEADER: self.identity,
        }


def identity_token(identity: Sequence[PolicyIdentity]) -> str:
    return policy_token({"files": [item.model_dump(mode="json") for item in identity]})


def presented_by(headers: Mapping[str, str]) -> Presented | None:
    build = headers.get(BUILD_HEADER)
    if build is None:
        return None  # every client from before this guard
    return Presented(build, headers.get(POLICY_HEADER, ""), headers.get(IDENTITY_HEADER, ""))


def stop_reason(
    *,
    intent: str | None,
    requester: Presented | None,
    daemon: Presented,
    installed_build: str,
    policy_error: str | None,
) -> str | None:
    """Why the daemon stops for this request, or None when it keeps serving."""
    if intent == "user":
        return "asked by the person"
    if installed_build != daemon.build:
        return "the installed code changed"
    if policy_error:
        return "the policy could not be loaded"
    # Only a client that runs this daemon's code computes a comparable fingerprint.
    if requester is not None and requester.build == daemon.build and requester != daemon:
        return "a current client has another configuration"
    return None
