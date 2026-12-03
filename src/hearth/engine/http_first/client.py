"""The plain request: hearth's own identified client, as the direct tier sends it."""

from hearth.engine.direct.client import DirectClient
from hearth.ports import Gatekeeper

# Larger than the static reader's 512 KiB: documentation and reference pages run to
# several hundred kilobytes of markup. A larger page is read in the browser.
HTML_CAP = 4 * 1024 * 1024


def plain_client(gate: Gatekeeper) -> DirectClient:
    """Admission, pacing, the private-network guard and the size cap apply to every hop.

    The public-HTML mode asks for HTML, keeps no cookies between requests and drops the
    body of a refusal; the user agent is the direct tier's own `hearth/<version>`.
    """
    return DirectClient(gate, public_html=True, html_cap=HTML_CAP, plain_attempt=True)
