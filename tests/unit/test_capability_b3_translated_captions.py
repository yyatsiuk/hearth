from unittest.mock import Mock, patch

import pytest
from evals.capability import capture
from evals.capability.network import DownloadFailed, Reject
from evals.capability.pools import LiveSource


def _source(rejects: bool) -> LiveSource:
    source = LiveSource.__new__(LiveSource)
    source.net = Mock()
    source.translated_429_rejects = rejects
    return source


def test_the_scored_draw_rejects_a_refused_translated_track_at_once() -> None:
    refused = capture.TranslatedCaptionRefused("translated caption track answered HTTP 429")
    with patch.object(capture, "captions", side_effect=refused):
        with pytest.raises(Reject, match="translated caption track refused"):
            _source(True)._captions("https://video.example/watch?v=a", False)
        with pytest.raises(DownloadFailed):
            _source(False)._captions("https://video.example/watch?v=a", False)
