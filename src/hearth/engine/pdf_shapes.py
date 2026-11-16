"""Read a page's drawn paths from PDFium as straight segments and axis-aligned rectangles."""

import ctypes
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pypdfium2.raw as pdfium_c

from hearth.engine.pdf_frame import Bbox, Frame

_AXIS = 0.01  # Coordinates this close are the same edge when testing for a rectangle.

Matrix = tuple[float, float, float, float, float, float]
Point = tuple[float, float]
_IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class Shape:
    """A painted path in top-left page coordinates."""

    stroked: bool
    bbox: Bbox
    lines: tuple[Bbox, ...] = ()  # Straight segments as (x0, y0, x1, y1).
    rects: tuple[Bbox, ...] = ()  # Closed axis-aligned rectangles.


def _matrix(handle: Any) -> Matrix:
    m = pdfium_c.FS_MATRIX()
    if not pdfium_c.FPDFPageObj_GetMatrix(handle, m):
        return _IDENTITY
    return (m.a, m.b, m.c, m.d, m.e, m.f)


def _then(inner: Matrix, outer: Matrix) -> Matrix:
    a, b, c, d, e, f = inner
    p, q, r, s, t, u = outer
    return (
        a * p + b * r,
        a * q + b * s,
        c * p + d * r,
        c * q + d * s,
        e * p + f * r + t,
        e * q + f * s + u,
    )


def page_objects(page: Any) -> Iterator[tuple[Any, int, Matrix]]:
    """Every page object in content order, with its type and matrix to page space, including
    the objects inside form XObjects."""
    stack = [
        (pdfium_c.FPDFPage_GetObject(page, i), _IDENTITY)
        for i in reversed(range(pdfium_c.FPDFPage_CountObjects(page)))
    ]
    while stack:
        handle, parent = stack.pop()
        kind = pdfium_c.FPDFPageObj_GetType(handle)
        matrix = _then(_matrix(handle), parent)
        yield handle, kind, matrix
        if kind == pdfium_c.FPDF_PAGEOBJ_FORM:
            count = pdfium_c.FPDFFormObj_CountObjects(handle)
            stack.extend(
                (pdfium_c.FPDFFormObj_GetObject(handle, i), matrix) for i in reversed(range(count))
            )


def _subpaths(handle: Any, matrix: Matrix) -> list[tuple[list[Point], list[bool], bool]]:
    """Each subpath's points, whether each step to a point is straight, and if it closes."""
    a, b, c, d, e, f = matrix
    x, y = ctypes.c_float(), ctypes.c_float()
    result: list[tuple[list[Point], list[bool], bool]] = []
    for index in range(pdfium_c.FPDFPath_CountSegments(handle)):
        segment = pdfium_c.FPDFPath_GetPathSegment(handle, index)
        if not segment or not pdfium_c.FPDFPathSegment_GetPoint(segment, x, y):
            continue
        point = (a * x.value + c * y.value + e, b * x.value + d * y.value + f)
        kind = pdfium_c.FPDFPathSegment_GetType(segment)
        if kind == pdfium_c.FPDF_SEGMENT_MOVETO or not result:
            result.append(([point], [], False))
        else:
            result[-1][0].append(point)
            result[-1][1].append(kind == pdfium_c.FPDF_SEGMENT_LINETO)
        if pdfium_c.FPDFPathSegment_GetClose(segment):
            points, straight, _ = result[-1]
            result[-1] = (points, straight, True)
    return result


def _edges(points: list[Point], straight: list[bool], closed: bool) -> list[tuple[Point, Point]]:
    edges = [(points[i], points[i + 1]) for i in range(len(straight)) if straight[i]]
    if closed and points[-1] != points[0]:
        edges.append((points[-1], points[0]))
    return [(p, q) for p, q in edges if p != q]


def _rect(edges: list[tuple[Point, Point]], complete: bool) -> Bbox | None:
    # The `re` operator and four-sided axis-aligned outlines both describe a rectangle.
    if not complete or len(edges) != 4:
        return None
    flat = [abs(p[1] - q[1]) < _AXIS for p, q in edges]
    upright = [abs(p[0] - q[0]) < _AXIS for p, q in edges]
    if flat != upright[1:] + upright[:1] or any(h == v for h, v in zip(flat, upright, strict=True)):
        return None  # Sides must alternate between horizontal and vertical.
    xs = [p[0] for p, _ in edges]
    ys = [p[1] for p, _ in edges]
    return min(xs), min(ys), max(xs), max(ys)


def _shape(handle: Any, matrix: Matrix, frame: Frame) -> Shape | None:
    fill, stroke = ctypes.c_int(), ctypes.c_int()
    if not pdfium_c.FPDFPath_GetDrawMode(handle, fill, stroke) or not (fill.value or stroke.value):
        return None  # Clipping-only paths paint nothing.
    lines: list[Bbox] = []
    rects: list[Bbox] = []
    corners: list[Point] = []
    for points, straight, closed in _subpaths(handle, matrix):
        corners.extend(points)
        edges = _edges(points, straight, closed)
        complete = all(straight) and (closed or points[-1] == points[0])
        if (rect := _rect(edges, complete)) is not None:
            rects.append(frame.box(*rect))
        else:
            lines.extend((*frame.point(*p), *frame.point(*q)) for p, q in edges)
    if not corners:
        return None
    xs = [p[0] for p in corners]
    ys = [p[1] for p in corners]
    bbox = frame.box(min(xs), min(ys), max(xs), max(ys))
    return Shape(bool(stroke.value), bbox, tuple(lines), tuple(rects))


def page_shapes(page: Any, frame: Frame) -> tuple[Shape, ...]:
    """Every painted path on the page, in drawing order."""
    return tuple(
        shape
        for handle, kind, matrix in page_objects(page)
        if kind == pdfium_c.FPDF_PAGEOBJ_PATH and (shape := _shape(handle, matrix, frame))
    )
