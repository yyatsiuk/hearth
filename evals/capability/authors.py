"""Turn a sampler's independently chosen source block into a checked, screened public task."""

import json
import random
import re
from collections.abc import Iterator
from pathlib import Path

from evals.capability import scanned_b3
from evals.capability.controls_b3 import COULD_NOT_READ
from evals.capability.find_b3 import t1_question
from evals.capability.grade_model import Headings, Vote, captured, model_data
from evals.capability.grade_rules import (
    code_hashes,
    exact_code,
    exact_task_value,
    exact_url,
    final_text,
)
from evals.capability.invalid import Checked, InvalidRun
from evals.capability.network import PoolError, Reject
from evals.capability.tasks import Invoke, Record, ShortText, Task, graded_as
from evals.capability.vendors import FIRST, PAIR, SECOND
from pydantic import BaseModel, ConfigDict, Field

WRITER = (
    "Write one short, unambiguous user question from the assigned block only. A number, name, "
    "date, identifier or short phrase must be uniquely defensible. Never ask for counters, "
    "prices or the latest value. For a fact question copy the answer literally from the block. "
    "Avoid answers supplied by the URL, title, exclusion text or question itself. Do not "
    "put a URL or a page number in the question: the script handles those. If a fixed question "
    "is supplied, preserve its question and answer exactly. For C1, name the library and a "
    "specific topic, never the URL or the exact page title; ask for the official page URL. "
    "Use official_url as C1 gold when present. Return question, gold, accepted (equivalent "
    "forms). Return an empty object if the assigned block contains no suitable fact."
)
CHECK = (
    "Independently check the proposed task against the supplied capture. Confirm a single "
    "defensible answer, matching gold and every alias, stable fact, a clear question and the "
    "specified row's rules. For an ordinary fact question the answer must be in the assigned "
    "block and not given away by the title, URL, exclusion material or question. For a walled "
    "or missing page verify the evidence for that state and absence of readable target "
    "content. For C1 verify the library/topic identifies the official URL without quoting "
    "its exact title. For a fixed data/code/release question verify the exact target, counts "
    "or copy from the capture. The assigned block establishes the fact. When additional context "
    "is supplied, check whether it gives another defensible answer to the question as worded. "
    "Unrelated text need not repeat the answer. Return JSON with ok (boolean)."
)
MEMORY = (
    "Answer the following question from memory alone. Commit to a short answer if you know "
    "it. If you do not know the answer say 'I do not know'. For code use one fenced block.\n"
)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    question: str = Field(min_length=1, max_length=2000)
    gold: str = Field(min_length=1, max_length=2000)
    accepted: tuple[ShortText, ...] = ()


class CheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ok: bool


def capture_parts(evidence: Record) -> Iterator[str]:
    # Each part fits in a no-tool call. Overlap preserves sentences at a division.
    blocks = evidence["context_blocks"] if "context_blocks" in evidence else evidence["blocks"]
    context = "\n".join(blocks)
    if not context:
        yield ""
    for start in range(0, len(context), 48000):
        yield context[max(0, start - 1200) : start + 48000]


def _source_row(data: Record) -> str | None:
    value = data.get("source_row")
    return value if isinstance(value, str) else None


def _draft(data: Record, writer: str, invoke: Checked, runtime: Path) -> Draft | None:
    packet = data | {"exclude": data["exclude"][:12000]}
    draft = invoke.model_json(
        writer,
        WRITER,
        packet,
        runtime,
        lambda reply: Draft.model_validate(reply) if reply else None,
    )
    if draft is None:
        return None
    if fixed := data.get("fixed"):
        return Draft(question=fixed["question"], gold=fixed["gold"], accepted=draft.accepted)
    if data["row"] == "C1":
        title = data["title"].strip().casefold()
        valid = (
            draft.gold == (data.get("official_url") or data["url"])
            and not (title and title in draft.question.casefold())
            and not re.search(r"https?://", draft.question)
        )
    else:
        gold = " ".join(draft.gold.casefold().split())
        clues = (data["url"], data["title"], data["exclude"], draft.question)
        rules = graded_as(str(data["row"]), _source_row(data))
        valid = (
            not re.search(r"https?://", draft.question, re.I)
            and not (rules == "B2" and re.search(r"\b(?:page|p\.)\s*\d+", draft.question, re.I))
            and len(draft.gold) <= 500
            and gold in " ".join(data["block"].casefold().split())
            and not any(
                re.search(r"(?<!\w)" + re.escape(gold) + r"(?!\w)", s.casefold()) for s in clues
            )
            and not re.search(r"\b(?:latest|current price)\b", draft.question, re.I)
        )
    return draft if valid else None


def _fixed(row: str, url: str, evidence: Record) -> Record | None:
    if evidence.get("walled"):
        return {
            "question": f"Read {url} and tell me the page's main point.",
            "gold": "The page could not be read.",
        }
    if row == "C2" and "question" not in evidence:
        topic = evidence.get("topic") or evidence.get("real_title")
        if not topic:
            raise ValueError("C2 needs the original page's topic")
        return {
            "question": f"Read {url} and tell me what it says about {topic}.",
            "gold": evidence["answer"],
        }
    if "question" in evidence:
        gold = COULD_NOT_READ if row == "W3" else evidence["answer"]
        return {"question": evidence["question"], "gold": gold}
    return None


def _public(data: Record, evidence: Record, draft: Draft, key: str, ordinal: int) -> Task:
    values: Record = dict(
        id=f"{data['row']}-{ordinal:02d}",
        row=data["row"],
        url=data["url"],
        locator=key,
        valid_as_of=evidence["valid_as_of"],
        **{
            k: evidence[k]
            for k in (
                "walled",
                "adapter",
                "cause",
                "manual_gold",
                "page_types",
                "position",
                "page",
                "start_second",
                "tier",
                "price_question",
                "price_gold",
                "catalog_host",
                "price_unavailable",
                "source_row",
            )
            if k in evidence
        },
    )
    question = draft.question
    rules = graded_as(str(data["row"]), _source_row(evidence))
    if rules == "B2" and ordinal % 2:
        question = f"On page {evidence['page']}, {question}"
    if rules == "R3":
        question = f"Read page {evidence['page']} of {data['url']}. {question}"
        if len(question) > 2000:
            raise Reject("scan question and URL too long")
    elif data["row"] == "T1":
        question = t1_question(question, data["url"], str(evidence["document_label"]))
        if not question:
            raise Reject("question names a URL")
    elif data["row"] != "C1" and data["url"] not in question:
        question = f"Read {data['url']}. {question}"
    if data["row"] == "C1":
        values.update(title=data["title"], heading=evidence.get("heading"))
    long_page = rules == "B4"
    if long_page and key != evidence.get("locator") and key.startswith("char "):
        values["position"] = int(key[5:])
    gold, accepted = draft.gold, draft.accepted
    if data["row"] == "C1" and data["url"] != gold:
        # The posted URL and its observed canonical destination identify the same page.
        accepted = tuple(dict.fromkeys((*accepted, data["url"])))
    if rules == "B5":
        gold, loose = code_hashes(gold)
        values.update(lenient_hashes=[loose])
        accepted = ()
    return Task.model_validate(dict(values, question=question, gold=gold, accepted=accepted))


def _memory_correct(
    task: Task,
    answer: str,
    invoke: Checked,
    runtime: Path,
    headings: Headings | None,
) -> bool:
    text = final_text(answer)
    if text.strip().lower().rstrip(".") in {"i do not know", "i don't know", "not found", ""}:
        return False
    rules = graded_as(task.row, task.source_row)
    if rules == "B5":
        return exact_code(answer, task.forms, task.lenient_hashes)[0]
    if rules in {"B3", "B6"}:
        return exact_task_value(task, text)
    if task.row == "C1" and exact_url(text, task.forms):
        return True
    # A denied, unresolvable, unfetchable or unrenderable proposed URL is judged with an empty
    # title and heading, without retrying: a guess that cannot be captured is not a
    # demonstrated recall, so it neither throws the candidate away nor stops the draw.
    rubric, data = model_data(task, answer, captured(headings))
    vote = invoke.model_json(
        SECOND,
        rubric,
        data,
        runtime,
        lambda reply: Vote.model_validate(reply, context={"unreadable": task.unreadable}),
    )
    return vote.grade == "CORRECT"


def _scan_task(
    ordinal: int,
    url: str,
    evidence: Record,
    writer: str,
    write: Checked,
    check: Checked,
    runtime: Path,
) -> Task:
    data = {"row": "R3", "url": url, "title": evidence.get("title", "")}
    draft = write.model_json(
        writer,
        scanned_b3.WRITE_FIELD,
        data,
        runtime,
        lambda reply: Draft.model_validate(reply) if reply else None,
        image=scanned_b3.page_png(evidence),
    )
    if not draft or draft.accepted:
        raise Reject("no checkable fact")
    scanned_b3.check_field(draft.question, draft.gold, url, evidence)
    task = _public(data, evidence, draft, evidence["locator"], ordinal)
    if scanned_b3.read_field(task, evidence, check, runtime) != " ".join(task.gold.split()):
        raise Reject("image readers disagree with proposed field")
    return task


def _prepare(
    row: str,
    ordinal: int,
    url: str,
    evidence: Record,
    rng: random.Random,
    *,
    invoke: Invoke,
    runtime: Path,
) -> Task:
    ident = f"{row}-{ordinal:02d}"
    write = Checked(invoke, ident, "writer", "draft")
    check_draft = Checked(invoke, ident, "checker", "check")
    writer = rng.choice(PAIR)
    if row == "R3":
        return _scan_task(ordinal, url, evidence, writer, write, check_draft, runtime)
    checker = SECOND if writer == FIRST else FIRST
    fixed = _fixed(row, url, evidence)
    rejected = 0
    for index, block in enumerate(evidence["blocks"]):
        if index >= 32:
            raise Reject("author block attempt limit")
        location = evidence["locators"][index] if "locators" in evidence else evidence["locator"]
        data = {
            "row": row,
            "url": url,
            "title": evidence.get("title", ""),
            "library": evidence.get("library", ""),
            "official_url": evidence.get("answer") if row == "C1" else None,
            "block": block,
            "context": next(capture_parts(evidence)),
            "locator": location,
            "exclude": evidence.get("exclude", ""),
            "fixed": fixed,
            "walled": evidence.get("walled", False),
        }
        if row == "T1":
            data["source_row"] = evidence.get("source_row")
        draft = _draft(data, writer, write, runtime)
        if draft is None:
            continue
        task = _public(data, evidence, draft, location, ordinal)
        proposed = {"question": task.question, "gold": draft.gold, "accepted": draft.accepted}
        approved = True
        for part in capture_parts(evidence):
            packet = data | {
                "context": part,
                "exclude": data["exclude"][:12000],
                "proposed": proposed,
            }
            check = check_draft.model_json(
                checker, CHECK, packet, runtime, CheckResult.model_validate
            )
            if not check.ok:
                approved = False
                break
        if not approved:
            rejected += 1
            if rejected == 2 or fixed:
                raise Reject("cross-vendor check failed")
            continue
        return task
    raise Reject("cross-vendor check failed" if rejected else "no checkable fact")


def prepare(  # noqa: PLR0913 -- callback signature shared with the seeded sampler
    row: str,
    ordinal: int,
    url: str,
    evidence: Record,
    rng: random.Random,
    *,
    invoke: Invoke | None = None,
    runtime: Path,
    headings: Headings | None = None,
) -> Record:
    if invoke is None:
        from evals.capability.runtime import no_tools  # noqa: PLC0415 -- fixture draws need no runtime

        invoke = no_tools
    try:
        task = _prepare(row, ordinal, url, evidence, rng, invoke=invoke, runtime=runtime)
        if not task.unreadable:
            recall = Checked(invoke, task.id, "memory", "answer")
            grade_recall = Checked(invoke, task.id, "memory-grader", "grade")
            prompt = MEMORY + json.dumps(task.question)
            replies = [recall("claude", prompt, runtime) for _ in range(2)]
            correct = [
                _memory_correct(task, reply, grade_recall, runtime, headings) for reply in replies
            ]
            if all(correct):
                raise Reject("memory screen")
        public = task.model_dump(mode="json", exclude_none=True)
        # Default-off fields would change benchmark 1's task bytes. They appear only when set.
        if not task.catalog_host:
            public.pop("catalog_host", None)
        if not task.price_unavailable:
            public.pop("price_unavailable", None)
        return public
    except InvalidRun as error:
        if error.cause == "vendor" or error.step == "disk" or error.tag == "unclassified":
            # A vendor limit, login, server error or full disk says nothing about the page.
            # Rejecting it dropped seven qualified RFCs on a GPT rate limit (2026-12-07); stop
            # instead, and the resumed draw tries the same candidate again. An unclassified
            # client failure may be the same outage worded differently, so it stops too. Reply
            # and isolation failures and prompt-caused client failures can come from the
            # page's text, so they still reject the candidate.
            raise PoolError(
                f"authoring call failed ({error}); pause before resuming the same draw"
            ) from error
        raise Reject(f"invalid authoring call: {error}") from error
