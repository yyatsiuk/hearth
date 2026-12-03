import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.async_api import Error

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.frames import attach_frames
from hearth.engine.snapshot.page import Node, Rect, walk


@dataclass(frozen=True)
class Frame:
    identifier: int
    parent_frame: "Frame | None" = None

    @property
    def url(self) -> str:
        return f"https://frames.example-forum.com/{self.identifier}"


class Session:
    def __init__(self, frame: Frame) -> None:
        self.frame = frame
        self.detached = False

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 99}}
        if method == "DOM.pushNodesByBackendIdsToFrontend":
            assert params is not None
            return {"nodeIds": params["backendNodeIds"]}
        if method == "DOM.getNodesForSubtreeByStyle":
            return {"nodeIds": []}
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": str(self.frame.identifier)}}}
        assert method == "DOM.getFrameOwner" and params is not None
        return {"backendNodeId": int(params["frameId"])}

    async def detach(self) -> None:
        self.detached = True


async def test_slow_sibling_frame_does_not_serialize_all_snapshots() -> None:
    main = Frame(0)
    siblings = [Frame(i, main) for i in range(1, 4)]
    nested = Frame(4, siblings[0])
    sessions: list[Session] = []
    pair_started = asyncio.Event()
    active = peak = started = 0
    close_pair_started = asyncio.Event()
    closing = close_peak = close_started = 0

    class BusySession(Session):
        async def detach(self) -> None:
            nonlocal closing, close_peak, close_started
            closing += 1
            close_started += 1
            close_peak = max(close_peak, closing)
            if close_started == 2:
                close_pair_started.set()
            try:
                async with asyncio.timeout(0.5):
                    await close_pair_started.wait()
                await asyncio.sleep(0)
                await super().detach()
            finally:
                closing -= 1

    async def new_session(frame: Frame) -> Session:
        session = BusySession(frame)
        sessions.append(session)
        return session

    async def read(session: Session, frame: Frame) -> Node:
        nonlocal active, peak, started
        active += 1
        started += 1
        peak = max(peak, active)
        if started == 2:
            pair_started.set()
        try:
            # A busy iframe must not prevent an independent sibling snapshot from starting.
            async with asyncio.timeout(0.5):
                await pair_started.wait()
            await asyncio.sleep(0)
            children = (Node("#text", text=f"Frame {frame.identifier} content."),)
            if frame == siblings[0]:
                children += (Node("iframe", backend_node_id=4),)
            return Node("body", children=children)
        finally:
            active -= 1

    page = SimpleNamespace(
        main_frame=main,
        frames=[nested, *reversed(siblings), main],
        context=SimpleNamespace(new_cdp_session=new_session),
    )
    root = Node("main", children=tuple(Node("iframe", backend_node_id=i) for i in range(1, 4)))
    result = await attach_frames(page, Session(main), root, read)  # type: ignore[arg-type]
    assert peak == 2
    assert close_peak == 2
    for i in range(1, 5):
        assert text_content(result).count(f"Frame {i} content.") == 1
    first = next(n for n in walk(result) if n.backend_node_id == 1)
    assert "Frame 4 content." in text_content(first)
    assert all(session.detached for session in sessions)


async def test_missing_frame_owners_and_their_descendants_are_not_read() -> None:
    main = Frame(0)
    readable = Frame(1, main)
    nested = Frame(2, readable)
    absent = [Frame(i, main) for i in range(3, 67)]
    descendants = [Frame(1000 + frame.identifier, frame) for frame in absent]
    sessions: list[Session] = []
    reads: list[int] = []

    async def new_session(frame: Frame) -> Session:
        session = Session(frame)
        sessions.append(session)
        return session

    async def read(session: Session, frame: Frame) -> Node:
        reads.append(frame.identifier)
        children = (Node("#text", text=f"Frame {frame.identifier} content."),)
        if frame == readable:
            children += (Node("iframe", backend_node_id=2),)
        return Node("body", children=children)

    # The browser frame list advanced after this parent snapshot was captured.
    root = Node("main", children=(Node("iframe", backend_node_id=1),))
    page = SimpleNamespace(
        main_frame=main,
        frames=[main, *absent, readable, nested, *descendants],
        context=SimpleNamespace(new_cdp_session=new_session),
    )
    result = await attach_frames(page, Session(main), root, read)  # type: ignore[arg-type]
    assert "Frame 1 content." in text_content(result)
    assert "Frame 2 content." in text_content(result)
    assert set(reads) == {1, 2}, "Reads without a captured owner cannot contribute any content"
    assert not any(session.frame in descendants for session in sessions)
    assert all(session.detached for session in sessions)


async def test_unattachable_slow_frames_do_not_exhaust_the_read_budget() -> None:
    main = Frame(0)
    absent = [Frame(1, main), Frame(2, main)]
    readable = Frame(3, main)
    sessions: list[Session] = []

    async def new_session(frame: Frame) -> Session:
        session = Session(frame)
        sessions.append(session)
        return session

    async def read(session: Session, frame: Frame) -> Node:
        if frame in absent:
            await asyncio.Event().wait()
        return Node("#text", text="The readable child finishes within the budget.")

    root = Node("main", children=(Node("iframe", backend_node_id=3),))
    page = SimpleNamespace(
        main_frame=main,
        frames=[main, *absent, readable],
        context=SimpleNamespace(new_cdp_session=new_session),
    )
    async with asyncio.timeout(0.5):
        result = await attach_frames(page, Session(main), root, read)  # type: ignore[arg-type]
    assert "readable child finishes" in text_content(result)
    assert all(session.detached for session in sessions)


async def test_inline_parent_keeps_readable_cross_origin_descendant() -> None:
    main = Frame(0)
    inline = Frame(1, main)
    nested = Frame(2, inline)

    async def new_session(frame: Frame) -> Session:
        if frame == inline:
            raise Error("This frame has no separate CDP target")
        return Session(frame)

    async def read(session: Session, frame: Frame) -> Node:
        assert frame == nested
        return Node("#text", text="Nested cross-origin content remains readable.")

    root = Node(
        "main",
        children=(
            Node("iframe", backend_node_id=1, children=(Node("iframe", backend_node_id=2),)),
        ),
    )
    page = SimpleNamespace(
        main_frame=main,
        frames=[nested, inline, main],
        context=SimpleNamespace(new_cdp_session=new_session),
    )
    result = await attach_frames(page, Session(main), root, read)  # type: ignore[arg-type]
    assert "Nested cross-origin content remains readable." in text_content(result)


@pytest.mark.parametrize("tag", ["div", "#text"])
async def test_non_frame_node_cannot_be_used_as_a_frame_owner(tag: str) -> None:
    main = Frame(0)
    child = Frame(1, main)
    reads: list[Frame] = []

    async def new_session(frame: Frame) -> Session:
        return Session(frame)

    async def read(session: Session, frame: Frame) -> Node:
        reads.append(frame)
        return Node("#text", text="Unattachable content.")

    root = Node("main", children=(Node(tag, backend_node_id=1),))
    page = SimpleNamespace(
        main_frame=main, frames=[main, child], context=SimpleNamespace(new_cdp_session=new_session)
    )
    result = await attach_frames(page, Session(main), root, read)  # type: ignore[arg-type]
    assert result == root
    assert reads == []


@pytest.mark.parametrize(
    ("wrapper", "hidden_id", "hidden_style", "observed", "should_read"),
    [
        ("plain", 1, ("display", "none"), False, False),
        ("plain", 2, ("display", "none"), False, False),
        ("plain", 2, ("visibility", "hidden"), False, False),
        ("plain", 1, ("visibility", "collapse"), False, False),
        ("plain", 1, ("opacity", "0"), False, False),
        ("plain", 1, ("opacity", "0"), True, True),
        ("details", 1, ("display", "none"), False, True),
        ("tabpanel", 2, ("display", "none"), False, True),
        ("accordion", 2, ("display", "none"), False, True),
        ("deferred", 0, ("display", "none"), False, True),
        ("plain", 0, ("display", "none"), False, True),
        ("outer-hidden", 3, ("display", "none"), False, False),
        ("outer-rendered", 3, ("display", "none"), False, True),
    ],
)
async def test_only_proven_hidden_nonrevealable_frame_owners_are_skipped(
    wrapper: str,
    hidden_id: int,
    hidden_style: tuple[str, str],
    observed: bool,
    should_read: bool,
) -> None:
    main, reads = Frame(0), []
    child = Frame(1, main)
    owner = Node("iframe", backend_node_id=1, was_visible=observed)
    attrs = {"role": "tabpanel"} if wrapper == "tabpanel" else {}
    if wrapper == "accordion":
        attrs = {"class": "article-accordion"}
    parent = Node(
        "details" if wrapper in {"details", "outer-hidden", "outer-rendered"} else "div",
        attrs=attrs,
        styles={"content-visibility": "auto"} if wrapper == "deferred" else {},
        backend_node_id=2,
        children=(owner,),
    )
    # A display:none ancestor has no captured layout; a rendered ancestor may change later.
    root = Node(
        "main",
        backend_node_id=3,
        rect=None if wrapper == "outer-hidden" else Rect(0, 0, 500, 300),
        children=(parent,),
    )

    class StylesSession(Session):
        async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if method == "DOM.getDocument":
                return {"root": {"nodeId": 103}}
            if method == "DOM.pushNodesByBackendIdsToFrontend":
                assert params is not None
                return {"nodeIds": [value + 100 for value in params["backendNodeIds"]]}
            if method == "DOM.getNodesForSubtreeByStyle":
                assert params is not None and params.get("pierce") is True
                matches = {"name": hidden_style[0], "value": hidden_style[1]}
                return {
                    "nodeIds": [hidden_id + 100]
                    if hidden_id and matches in params["computedStyles"]
                    else []
                }
            return await super().send(method, params)

    async def new_session(frame: Frame) -> Session:
        return Session(frame)

    async def read(session: Session, frame: Frame) -> Node:
        reads.append(frame)
        return Node("#text", text="A useful child frame.", rect=Rect(0, 0, 300, 30))

    page = SimpleNamespace(
        main_frame=main, frames=[main, child], context=SimpleNamespace(new_cdp_session=new_session)
    )
    result = await attach_frames(page, StylesSession(main), root, read)  # type: ignore[arg-type]
    assert bool(reads) is should_read
    assert ("A useful child frame." in text_content(result)) is should_read


async def test_unavailable_owner_styles_do_not_discard_unknown_frame_content() -> None:
    main, child = Frame(0), Frame(1, Frame(0))

    class ChangedSession(Session):
        async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if method == "DOM.getNodesForSubtreeByStyle":
                raise Error("Node changed during capture")
            return await super().send(method, params)

    async def new_session(frame: Frame) -> Session:
        return Session(frame)

    async def read(session: Session, frame: Frame) -> Node:
        return Node("#text", text="Unknown visibility remains readable.")

    page = SimpleNamespace(
        main_frame=main, frames=[main, child], context=SimpleNamespace(new_cdp_session=new_session)
    )
    root = Node("main", children=(Node("iframe", backend_node_id=1),))
    result = await attach_frames(page, ChangedSession(main), root, read)  # type: ignore[arg-type]
    assert "Unknown visibility remains readable." in text_content(result)


@pytest.mark.parametrize("wrapper", ["details", "tabpanel", "accordion", "math"])
async def test_reveal_protection_crosses_separately_captured_frame_targets(wrapper: str) -> None:
    main = Frame(0)
    child = Frame(1, main)
    nested = Frame(2, child)
    reads: list[int] = []
    attrs = {"role": "tabpanel"} if wrapper == "tabpanel" else {}
    if wrapper == "accordion":
        attrs = {"class": "article-accordion"}
    root = Node(
        "details" if wrapper == "details" else "math" if wrapper == "math" else "section",
        attrs=attrs,
        children=(Node("iframe", backend_node_id=1),),
    )

    async def new_session(frame: Frame) -> Session:
        return Session(frame)

    async def read(session: Session, frame: Frame) -> Node:
        reads.append(frame.identifier)
        if frame == child:
            return Node(
                "body", children=(Node("iframe", backend_node_id=2, styles={"display": "none"}),)
            )
        return Node("#text", text="Nested protected content remains readable.")

    page = SimpleNamespace(
        main_frame=main,
        frames=[main, child, nested],
        context=SimpleNamespace(new_cdp_session=new_session),
    )
    result = await attach_frames(page, Session(main), root, read)  # type: ignore[arg-type]
    assert reads == [1, 2]
    assert "Nested protected content remains readable." in text_content(result)


@pytest.mark.parametrize("include_layoutless_sibling", [False, True])
async def test_captured_iframe_layout_survives_later_contents_wrapper_hiding(
    include_layoutless_sibling: bool,
) -> None:
    main = Frame(0)
    visible = Frame(1, main)
    layoutless = Frame(2, main)
    reads: list[int] = []
    owners = (Node("iframe", backend_node_id=1, rect=Rect(0, 0, 400, 300)),)
    if include_layoutless_sibling:
        owners += (Node("iframe", backend_node_id=2),)
    root = Node(
        "main",
        rect=Rect(0, 0, 500, 400),
        backend_node_id=20,
        children=(
            Node("div", backend_node_id=10, styles={"display": "contents"}, children=owners),
        ),
    )

    class LaterHiddenSession(Session):
        async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if method == "DOM.getNodesForSubtreeByStyle":
                assert params is not None
                return {
                    "nodeIds": [10]
                    if {"name": "display", "value": "none"} in params["computedStyles"]
                    else []
                }
            return await super().send(method, params)

    async def new_session(frame: Frame) -> Session:
        return Session(frame)

    async def read(session: Session, frame: Frame) -> Node:
        reads.append(frame.identifier)
        return Node("#text", text="Already rendered iframe text survives the live style change.")

    page = SimpleNamespace(
        main_frame=main,
        frames=[main, visible, *([layoutless] if include_layoutless_sibling else [])],
        context=SimpleNamespace(new_cdp_session=new_session),
    )
    result = await attach_frames(page, LaterHiddenSession(main), root, read)  # type: ignore[arg-type]
    assert reads == [1]
    assert "Already rendered iframe text survives" in text_content(result)
