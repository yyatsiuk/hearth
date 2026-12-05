"""Order one search's results: the learned model where it applies, the formula elsewhere.

The model reads the features of `features.py`. It was trained on searches answered by one
fixed set of engines, so it orders only searches that asked exactly those engines; any
other search (other categories, the CJK engines, a custom engine list) keeps the formula's
order. Pure functions of their input.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from importlib import resources
from pathlib import Path

from pydantic import ValidationError

from hearth.models import SearchResult
from hearth.search.features import PageText, listing_features, page_features, query_terms
from hearth.search.freshness import prefer_period
from hearth.search.fusion import FusedResult
from hearth.search.phrases import missing, outside_quotes, patterns
from hearth.search.topic import content_terms, matching_stems
from hearth.search.trees import ModelPayload, TreeModel

logger = logging.getLogger(__name__)
MODEL_FILE = "ranker.json"
# With one engine left the model would be ordering on evidence it never trained on.
_MIN_ENGINES = 2
# An engine taken off the list since training is ranked as an engine that failed, which is
# what it did on every search before: swisscows answered "access denied" (HTTP 402) to
# every request from 2026-11-30 (searxng/settings.yml). Two missing would be a mix the
# model has not seen.
_MAX_UNASKED = 1


def unasked(model: TreeModel, requested: Sequence[str]) -> frozenset[str]:
    """The model's engines this search did not ask, counted as failed."""
    return frozenset(model.engines) - frozenset(requested)


def _stamp(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None  # The loader below reports the unreadable file once.
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=1)
def _load(path: Path, stamp: tuple[int, int, int, int] | None) -> TreeModel | None:
    try:
        return TreeModel(ModelPayload.model_validate_json(path.read_text("utf-8")))
    except (OSError, ValidationError) as exc:
        logger.warning(
            {"operation": "diagnostic", "event": "ranker_unavailable", "reason": type(exc).__name__}
        )
        return None


def packaged_model() -> TreeModel | None:
    """The model shipped with hearth, or None when it is absent or unreadable.

    Read again when the file changes. An update that replaces only this file does not
    restart the daemon, which identifies its build by the Python files (daemon/build.py),
    so a running daemon would otherwise keep ranking with the old model.
    """
    path = Path(str(resources.files("hearth.search").joinpath(MODEL_FILE)))
    return _load(path, _stamp(path))


def model_for_choice(model: TreeModel | None, disabled: tuple[str, ...]) -> TreeModel | None:
    # Only the historical missing engine is represented as a failure in the default mix.
    # A deliberate opt-out supplies no failure observation to the trained model.
    return None if model and set(model.engines).intersection(disabled) else model


def model_applies(
    model: TreeModel | None, requested: Sequence[str], failed: frozenset[str]
) -> bool:
    if model is None or not set(requested) <= set(model.engines):
        return False
    if len(unasked(model, requested)) > _MAX_UNASKED:
        return False
    return len(set(requested) - failed) >= _MIN_ENGINES


def rank(
    query: str,
    fused: Sequence[FusedResult],
    requested: Sequence[str],
    failed: frozenset[str],
    *,
    pages: Mapping[str, PageText] | None = None,
    model: TreeModel | None = None,
) -> tuple[FusedResult, ...]:
    """Best first. `fused` is every result in the formula's order; `pages` those read.

    A result missing from `pages` was not read. Without a model that applies, the
    formula's order stands and pages that turned out unreadable move below the rest.
    """
    read = pages or {}
    ordered = _base_rank(query, fused, requested, failed, read, model)
    ordered = prefer_period(query, ordered, read)
    # Once pages were read, preserve their evidence within each mandatory phrase tier.
    key = _phrase_key(query, qualifiers=not read)
    return tuple(sorted(ordered, key=lambda row: key(row.result))) if key else ordered


def order_quoted_listings(
    query: str, rows: tuple[SearchResult, ...], *, qualifiers: bool
) -> tuple[SearchResult, ...]:
    key = _phrase_key(query, qualifiers=qualifiers)
    return tuple(sorted(rows, key=key)) if key else rows


def _phrase_key(
    query: str, *, qualifiers: bool
) -> Callable[[SearchResult], tuple[bool, int, int, bool]] | None:
    phrases = patterns(query)
    if not phrases:
        return None
    terms = content_terms(outside_quotes(query)) if qualifiers else ()

    def priority(row: SearchResult) -> tuple[bool, int, int, bool]:
        fields = (row.title, row.snippet, row.url)
        partial = missing(phrases, *fields)
        if partial or not terms:
            return partial, 0, 0, False
        # "Lithium batteries" alone gives no evidence of the requested recycling process.
        # Break equal coverage by the subject named in the title before incidental mentions.
        return (
            False,
            -matching_stems(terms, *fields),
            -matching_stems(terms, row.title, "", ""),
            missing(phrases, row.title, "", ""),
        )

    return priority


def _base_rank(
    query: str,
    fused: Sequence[FusedResult],
    requested: Sequence[str],
    failed: frozenset[str],
    read: Mapping[str, PageText],
    model: TreeModel | None,
) -> tuple[FusedResult, ...]:
    # A query with no word at all gives the model nothing to match on. A query in another
    # script is also tokenized (text/words.py). The model was trained on English
    # queries only; on recorded engine answers to 12 questions in 11 languages it put 71 of
    # 72 first-six results on topic, the formula's order 53 (evals/search/multilingual.yaml).
    if model is None or not model_applies(model, requested, failed) or not query_terms(query):
        dead = {url for url, page in read.items() if not page.readable}
        alive = (f for f in fused if f.result.url not in dead)
        return (*alive, *(f for f in fused if f.result.url in dead))
    failed |= unasked(model, requested)
    rows = listing_features(query, fused, model.engines, failed)
    evidence = page_features(query, fused, [read.get(f.result.url) for f in fused])
    scores = model.score([{**row, **page} for row, page in zip(rows, evidence, strict=True)])
    # Equal scores keep the formula's order.
    order = sorted(range(len(fused)), key=lambda index: (-scores[index], index))
    return tuple(fused[index] for index in order)
