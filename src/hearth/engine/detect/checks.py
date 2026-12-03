"""Which blocked results a person can pass once in the unlock window, and how to say so."""

import shlex

from hearth.engine.detect.verdict import GENERIC_ADVICE
from hearth.models import BlockInfo, Document

# Interactive checks a person can pass (engine/detect/verdict.py). waf_generic is detected only
# from a human-verification prompt or a single-button visitor-check form, which a person
# can pass. Not offered for a bare 403 (a refusal), a rate limit
# (waiting is the answer), a login wall (an account, not a check) or an Akamai reference
# page (a firewall refusal with nothing to pass).
PASSABLE_KINDS = frozenset({"cloudflare_challenge", "datadome", "perimeterx", "waf_generic"})
# A person can also solve a puzzle in the unlock window. The connected browser cannot.
_UNLOCK_KINDS = PASSABLE_KINDS | {"verification_widget"}
# How long a check that clears on its own is waited for: by the recovery browser instead of
# the ordinary 15 s, and by the user's browser, which otherwise watched a check until its
# read's time ran out. On 2026-11-26 checks cleared 1.8-2.0 s (FlightAware twice, wikidocs),
# 4.9 s (Broadway Direct) and 6.3-7.1 s (TickPick twice) after they showed; a Broadway Direct
# and a congress.gov check that never cleared held their reads 15.1 s each (docs/DESIGN.md
# section 5, Failing fast).
CHECK_CLEARS_S = 8.0


def passable(document: Document) -> bool:
    if document.block is None:
        return False
    if document.status == "consent_wall":
        return True
    return document.status == "blocked" and document.block.kind in _UNLOCK_KINDS


def archived_check(document: Document) -> bool:
    # The stored original_state also exists on copies cached before unlock hints.
    return "archived_copy" in document.diagnostics.warnings and any(
        document.meta.get("original_state") == f"is blocked ({kind})" for kind in PASSABLE_KINDS
    )


def unlock_command(url: str) -> str:
    # Quoted, so a URL with & or ? can be pasted into a shell as it is.
    return f"hearth unlock {shlex.quote(url)}"


def with_unlock_hint(document: Document, url: str) -> Document:
    """Name the unlock command in a passable result's next step."""
    if archived_check(document):
        return document.model_copy(
            update={"meta": {**document.meta, "live_unlock": unlock_command(url)}}
        )
    if not passable(document) or document.block is None:
        return document
    current = document.block.suggestion
    if "hearth unlock" in current:
        return document
    if site := document.meta.get("stale_pass_site"):
        outcome = (
            "did not get through" if document.block.kind == "verification_widget" else "expired"
        )
        suggestion = (
            f"The pass for {site} {outcome} and was removed. Ask the user to run "
            f"`{unlock_command(url)}` again, then retry once."
        )
        return _with_block(document, document.block.model_copy(update={"suggestion": suggestion}))
    hint = (
        "person can pass this check once in a Chrome window hearth opens: ask the user to "
        f"run `{unlock_command(url)}`, then retry once. Do not retry before that."
    )
    # Advice written for one site (Reddit's API credentials) is the lasting fix: it stays
    # first and unlock is the second option. The detector's generic advice is replaced.
    suggestion = f"A {hint}" if current in GENERIC_ADVICE else f"{current} Or a {hint}"
    return _with_block(document, document.block.model_copy(update={"suggestion": suggestion}))


def stale_pass(document: Document, site: str) -> Document:
    """Cache the failed pass as evidence. Today's policy decides whether to offer another."""
    assert document.block is not None
    evidence = document.block.evidence.removesuffix(".")
    return document.model_copy(
        update={
            "block": document.block.model_copy(
                update={"evidence": f"{evidence}; the stored pass for {site} no longer passes it"}
            ),
            "meta": {**document.meta, "stale_pass_site": site},
        }
    )


def _with_block(document: Document, block: BlockInfo) -> Document:
    return document.model_copy(update={"block": block})
