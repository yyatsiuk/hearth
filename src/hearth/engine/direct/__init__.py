"""The plain HTTP reader and its response limits."""

from hearth.engine.direct.client import (
    DETECT_INLINE_BYTES,
    JSON_ERROR_CAP,
    PDF_CAP,
    PUBLIC_HTML_ACCEPT,
    PUBLIC_HTML_CAP,
    TEXT_CAP,
    BodyTooLarge,
    DirectClient,
    RawResource,
    ResourceKind,
    UnusablePublicBody,
    content_kind,
    decoded,
    decoded_headers,
    looks_direct,
    varies_on_accept,
)

__all__ = [
    "DETECT_INLINE_BYTES",
    "JSON_ERROR_CAP",
    "PDF_CAP",
    "PUBLIC_HTML_ACCEPT",
    "PUBLIC_HTML_CAP",
    "TEXT_CAP",
    "BodyTooLarge",
    "DirectClient",
    "RawResource",
    "ResourceKind",
    "UnusablePublicBody",
    "content_kind",
    "decoded",
    "decoded_headers",
    "looks_direct",
    "varies_on_accept",
]
