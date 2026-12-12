"""Sort a failed yt-dlp metadata read into a rejected candidate or a paused draw.

yt-dlp builds its error from YouTube's playability reason (yt_dlp/extractor/youtube/_video.py in
2026.11.23). A private or removed video is a property of the candidate, so it is rejected. A bot
check or a rate limit says nothing about the video, so the draw pauses and resumes with the same
seed. Anything else also pauses: an unknown failure must not drop a candidate from the sample.
"""

import importlib
import re

from evals.capability.network import PoolError, QuotaError, Reject

# YouTube asked this client to stop: its bot check, its rate limit, a captcha, or player replies
# for another video, which yt-dlp reads as a blocked address.
PAUSES = re.compile(
    r"not a bot|content isn't available, try again later|captcha|ip is likely being blocked"
)

# In order: a private video and an age gate both say "sign in", and a geo block and a removed
# video can both begin "Video unavailable".
REJECTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("video geo-restricted", re.compile(r"available in your country|from your location")),
    ("video private", re.compile(r"\bprivate video\b")),
    (
        "video age-restricted",
        re.compile(r"confirm your age|age-restricted|inappropriate for some users"),
    ),
    ("video members only", re.compile(r"members-only|join this channel")),
    ("video not started", re.compile(r"live event will begin|premieres? (?:in|will begin)")),
    ("video DRM-protected", re.compile(r"\bdrm protected\b")),
    (
        "video unavailable",
        re.compile(
            r"video unavailable|video is (?:unavailable|not available)|isn't available anymore"
            r"|no longer available|has been removed|does not exist"
            # A past live stream whose recording YouTube does not serve (2026-12-12).
            r"|recording is not available"
        ),
    ),
)

# Every reason above. Block A judges such a video by its visible page instead (PROTOCOL.md:33).
UNPLAYABLE = frozenset(reason for reason, _ in REJECTS)


def video_failure(error: Exception) -> Exception:
    """The exception that replaces a yt-dlp DownloadError, judged by its underlying cause."""
    utils = importlib.import_module("yt_dlp.utils")
    networking = importlib.import_module("yt_dlp.networking.exceptions")
    cause = (getattr(error, "exc_info", None) or (None, None, None))[1]
    if isinstance(cause, networking.network_exceptions):
        return PoolError("video request failed; retry with the same seed")
    if isinstance(cause, utils.GeoRestrictedError):
        return Reject("video geo-restricted")
    message = str(getattr(cause, "orig_msg", None) or error)
    text = message.casefold().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    if PAUSES.search(text):
        return QuotaError("YouTube asked the run to pause; resume the same draw later")
    for reason, pattern in REJECTS:
        if pattern.search(text):
            return Reject(reason)
    return PoolError("video metadata unavailable; retry or inspect privately")
