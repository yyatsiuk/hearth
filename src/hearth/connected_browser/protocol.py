"""Bounded messages between the installed extension and the local daemon."""

import logging
from typing import Annotated, Any, Literal

from pydantic import Base64Bytes, ConfigDict, Field, TypeAdapter, field_validator

from hearth.models import Frozen
from hearth.origin import normalize_connected_url, normalize_origin

MAX_WIRE_BYTES = 16 * 1024 * 1024
EXTENSION_ID = "lohdnmdblhefccmhplgieblkhpcegohe"
# The Chrome Web Store gave its copy this ID at the first upload.
STORE_EXTENSION_ID = "mgpffobhheklacjcpcpbbopniofojkmb"
# The store package is one file for every computer, so its native host name is fixed.
STORE_HOST_NAME = "com.hearth.reader"
logger = logging.getLogger(__name__)


class Message(Frozen):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class Hello(Message):
    type: Literal["hello"] = "hello"
    version: Literal[1]
    connected: bool
    resume: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    origins: tuple[str, ...] = Field(default=(), max_length=100)

    @field_validator("origins")
    @classmethod
    def exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        origins = []
        for value in values:
            try:
                origins.append(normalize_origin(value))
            except ValueError:
                # A Chrome-valid site can be unsupported by Hearth's policy codec.
                # Keep other grants usable, without logging any browser site names.
                logger.warning("Ignoring an unsupported connected-browser origin")
        return tuple(dict.fromkeys(origins))


class StartupProbe(Message):
    type: Literal["startup"]
    profile: bool = Field(strict=True)


class KeepaliveProbe(Message):
    type: Literal["keepalive"]
    profile: bool = Field(strict=True)
    hello: Hello


class Pause(Message):
    type: Literal["pause"]


class SiteAccess(Message):
    type: Literal["site_access"]
    all_hosts: bool = Field(strict=True)


class Profile(Message):
    type: Literal["profile"]
    startup: bool = Field(strict=True)


BUILD_PATTERN = r"^[0-9a-f]{64}$"
BuildId = Annotated[str, Field(pattern=BUILD_PATTERN)]


class BuildReport(Message):
    type: Literal["build"]
    running: BuildId
    manifest: BuildId | None = None
    attempted: BuildId | None = None
    resource_filter: bool = Field(default=False, strict=True)


class Authorize(Message):
    type: Literal["authorize"] = "authorize"
    id: str = Field(min_length=1, max_length=64)
    request: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=8192)
    method: Literal["GET"]


class TracedRequest(Message):
    """One content request of the owned tab: where it went and when, never its query."""

    origin: str = Field(max_length=300, pattern=r"^https?://[^/?#\s]+$")
    path: str = Field(max_length=512, pattern=r"^/[^?#]*$")
    method: str = Field(min_length=1, max_length=16)
    type: Literal["Script", "Stylesheet", "XHR", "Fetch"]
    data: bool
    status: int | None = Field(default=None, ge=0, le=999)
    failed: bool = False
    start_ms: int | None = Field(default=None, ge=0, le=600_000)
    end_ms: int | None = Field(default=None, ge=0, le=600_000)


class CaptureTrace(Message):
    """Why the extension stopped waiting, and the content requests it saw meanwhile."""

    ended_by: Literal["settled", "data_cap", "settle_cap", "deadline"]
    settled: bool
    requests: tuple[TracedRequest, ...] = Field(default=(), max_length=20)
    requests_dropped: int = Field(default=0, ge=0)


class Capture(Message):
    type: Literal["result"] = "result"
    id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=8192)
    final_url: str = Field(min_length=1, max_length=8192)
    title: str = Field(default="", max_length=8192)
    http_status: int | None = Field(default=None, ge=100, le=599)
    headers: dict[str, str] = Field(default_factory=dict, max_length=10)
    snapshot: dict[str, Any]
    incomplete: bool = False
    frames_omitted: bool = False
    trace: CaptureTrace | None = None

    @field_validator("url", "final_url")
    @classmethod
    def read_url(cls, value: str) -> str:
        # Validate the authority but preserve route bytes for product admission.
        normalize_connected_url(value)
        return value

    @field_validator("headers")
    @classmethod
    def safe_headers(cls, values: dict[str, str]) -> dict[str, str]:
        headers = {
            k.lower(): v[:1024]
            for k, v in values.items()
            if k.lower() in {"content-type", "retry-after"}
        }
        if any(k.lower() == "cf-mitigated" and v.lower() == "challenge" for k, v in values.items()):
            headers["cf-mitigated"] = "challenge"
        return headers


class FileStart(Message):
    """The read's address answered with a file, not a page. Sent only when the read asked."""

    type: Literal["file_start"]
    id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=8192)
    final_url: str = Field(min_length=1, max_length=8192)
    http_status: int = Field(ge=200, le=599)
    headers: dict[str, str] = Field(default_factory=dict, max_length=10)
    body_taken: bool = Field(strict=True)  # Off for an error whose type hearth does not read.

    @field_validator("url", "final_url")
    @classmethod
    def read_url(cls, value: str) -> str:
        normalize_connected_url(value)
        return value

    @field_validator("headers")
    @classmethod
    def safe_headers(cls, values: dict[str, str]) -> dict[str, str]:
        kept = {"content-type", "content-disposition", "retry-after"}
        return {k.lower(): v[:1024] for k, v in values.items() if k.lower() in kept}


class FilePart(Message):
    type: Literal["file_part"]
    id: str = Field(min_length=1, max_length=64)
    data: Base64Bytes


class FileReady(Message):
    """The whole file was sent and its tab is closed."""

    type: Literal["file_ready"]
    id: str = Field(min_length=1, max_length=64)
    size: int = Field(ge=0)
    sized: bool = Field(strict=True)  # The site gave the length, and it matched.


class Failure(Message):
    type: Literal["error"] = "error"
    http_status: int | None = Field(default=None, ge=100, le=599)
    retry_after: str | None = Field(default=None, max_length=1024)
    id: str = Field(min_length=1, max_length=64)
    reason: Literal[
        "rate_limited",
        "origin_not_granted",
        "policy_denied",
        "timeout",
        "cancelled",
        "disconnected",
        "browser_unavailable",
        "busy",
        "navigation_failed",
        "unsupported_document",
        "frame_isolation_failed",
        "capture_failed",
        "too_large",
    ]


class CaptureCandidate(Message):
    type: Literal["capture_candidate"]
    capture: Capture
    owner_check: bool = Field(default=False, strict=True)

    @property
    def id(self) -> str:
        return self.capture.id


class CaptureReady(Message):
    type: Literal["capture_ready"]
    id: str = Field(min_length=1, max_length=64)


class CheckClicked(Message):
    """The extension clicked a check's checkbox. Sent only when the read asked for the report."""

    type: Literal["check_clicked"]
    id: str = Field(min_length=1, max_length=64)


Event = Annotated[
    Hello
    | Profile
    | SiteAccess
    | BuildReport
    | Authorize
    | Capture
    | Failure
    | CaptureCandidate
    | CaptureReady
    | CheckClicked
    | FileStart
    | FilePart
    | FileReady,
    Field(discriminator="type"),
]
EVENT = TypeAdapter(Event)
