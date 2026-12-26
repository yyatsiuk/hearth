"""Recover public table rows from a bounded scroll or data already held by the widget."""

import asyncio
import logging
import time
from dataclasses import replace

from playwright.async_api import Error, Page
from pydantic import TypeAdapter

from hearth.config import SettleSettings
from hearth.engine.browser.page_script import run
from hearth.engine.extract.drawn_tables import indexed_window_row, is_table, table_rows
from hearth.engine.snapshot.page import PageSnapshot, walk
from hearth.engine.snapshot.table_rows import COLUMN_LIMIT, ROW_LIMIT, TableReading, restore_rows

log = logging.getLogger(__name__)

_READINGS = TypeAdapter(tuple[TableReading, ...])

_SCAN = r"""async ({time, steps, rowLimit, colLimit}) => {
    const tables = 'table,[role="grid"],[role="treegrid"],[role="table"]';
    const rowSelector = 'tr,[role="row"]';
    const cells = 'td,th,[role="cell"],[role="gridcell"],[role="rowheader"],[role="columnheader"]';
    const clean = text => text.replace(/\s+/g, ' ').trim();
    const visible = el => !!el.getClientRects().length
        && el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
    const inTable = (table, selector) => [...table.querySelectorAll(selector)]
        .filter(el => el.closest(tables) === table);
    const column = c => c.matches('[role="columnheader"],th:not([scope="row"])');
    function rowIndex(row, indexAttr) {
        if (!row.hasAttribute(indexAttr)) return NaN;
        return Number(row.getAttribute(indexAttr)) + (indexAttr === 'data-index' ? 1 : 0);
    }
    function read(table, position, indexAttr) {
        const rows = [];
        for (const row of inTable(table, rowSelector)) {
            if (!visible(row)) continue;
            const columns = [...row.querySelectorAll(cells)]
                .filter(c => c.closest(rowSelector) === row && visible(c));
            if (!columns.length || columns.every(column)) continue;
            const index = indexAttr ? rowIndex(row, indexAttr) : ++position;
            if (!Number.isSafeInteger(index) || index < 1 || columns.length > colLimit
                || columns.some(c => c.colSpan > 1 || c.rowSpan > 1
                    || c.hasAttribute('aria-colspan') || c.hasAttribute('aria-rowspan'))) return [];
            const values = columns.map(c => {
                const text = clean(c.innerText);
                const links = (c.matches('a[href]') ? [c] : [...c.querySelectorAll('a[href]')])
                    .filter(visible);
                const href = links.length === 1 && clean(links[0].innerText) === text
                    && /^https?:/.test(links[0].href) && links[0].href.length <= 2000
                    ? links[0].href : null;
                return {text, href};
            });
            if (values.some(c => c.text.length > 1000)) return [];
            if (values.some(c => c.text)) rows.push({index, cells: values});
        }
        return rows;
    }

    function loaded(table) {
        // DataTables offers a read-only view of the active filter and sort, including
        // rows its AJAX source already supplied. Compare every currently displayed cell
        // before trusting raw values, since per-column renderers can change their meaning.
        const api = window.DataTable || window.jQuery?.fn?.dataTable;
        if (!table.matches('table.dataTable[id]') || !api?.isDataTable(table)) return null;
        const data = new api.Api(table);
        const info = data.page.info();
        const anchors = read(table, info.start, null);
        if (!anchors.length || info.recordsDisplay <= anchors.length
            || info.end - info.start !== anchors.length || info.recordsDisplay > rowLimit)
            return null;
        let rows = data.rows({search: 'applied', order: 'current'}).data().toArray();
        if (rows.length !== info.recordsDisplay) return null;
        const width = anchors[0].cells.length;
        if ((rows.length + 1) * width > 4096) return null;
        if (typeof rows[0] === 'object' && rows[0] && !Array.isArray(rows[0])) {
            const fields = data.columns(':visible').dataSrc().toArray();
            if (fields.length !== width || !fields.every(name => typeof name === 'string'
                && /^[A-Za-z_][A-Za-z_0-9]*$/.test(name))) return null;
            if (!rows.every(row => row && fields.every(name => Object.hasOwn(row, name))))
                return null;
            rows = rows.map(row => fields.map(name => row[name]));
        }
        if (!rows.every(row => Array.isArray(row) && row.length === width &&
            row.every(cell => (typeof cell === 'string' && cell.length <= 1000
                && !/[<>]/.test(cell))
                || (typeof cell === 'number' && Number.isFinite(cell))))) return null;
        if (rows.reduce((sum, row) => sum +
            row.reduce((subtotal, cell) => subtotal + String(cell).length, 0), 0) > 180000)
            return null;
        for (const anchor of anchors) {
            if (!anchor.cells.every(
                (cell, i) => !cell.href && cell.text === clean(String(rows[anchor.index - 1][i]))
            )) return null;
        }
        return {id: table.id, kind: 'loaded', total: rows.length, anchors,
            rows: rows.map((row, i) => ({index: i+1, cells: row.map(value => ({
                text: clean(String(value))
            }))}))};
    }

    function virtual(table) {
        const declared = Number(table.getAttribute('aria-rowcount'));
        const total = Number.isSafeInteger(declared) && declared > 0 && declared <= 10000000
            ? declared : null;
        const indexAttr = total ? 'aria-rowindex' : 'data-index';
        if (!total && table.tagName !== 'TABLE') return null;
        const first = read(table, 0, indexAttr);
        const headers = inTable(table, rowSelector).filter(row => {
            const columns = [...row.querySelectorAll(cells)].filter(visible);
            return columns.length && columns.every(column);
        });
        const width = first[0]?.cells.length;
        const count = Number(table.getAttribute('aria-colcount'));
        // Match all presented columns. Horizontal virtualization is not a vertical
        // row window: stitching it by position can put values under the wrong headers.
        if (!width || width < 2 || (count && count !== width) || headers.length !== 1
            || [...headers[0].querySelectorAll(cells)].filter(visible).length !== width
            || (total && first.length >= total - headers.length)
            || first.some(r => r.cells.length !== width)
            || new Set(first.map(row => row.index)).size !== first.length)
            return null;
        const probe = inTable(table, rowSelector).find(row =>
            rowIndex(row, indexAttr) === first[0].index && visible(row));
        if (!probe || (!total && (getComputedStyle(probe).position !== 'absolute'
            || !probe.style.transform.startsWith('translate')))) return null;
        let viewport = probe?.parentElement;
        for (; viewport && viewport !== document.body; viewport = viewport.parentElement) {
            if (!table.contains(viewport) && viewport.querySelectorAll(tables).length !== 1)
                return null;
            if (viewport.clientHeight >= 40 && viewport.scrollHeight > viewport.clientHeight + 4
                && /^(auto|scroll)$/.test(getComputedStyle(viewport).overflowY)) break;
        }
        if (!viewport || viewport === document.body || viewport.scrollTop > 1) return null;
        return {total, first, viewport, width, indexAttr};
    }

    const until = performance.now() + time;
    const results = [];
    const frame = () => new Promise(resolve => {
        const timer = setTimeout(resolve, 70);
        requestAnimationFrame(() => requestAnimationFrame(() => {
            clearTimeout(timer); resolve();
        }));
    });
    for (const table of document.querySelectorAll(tables)) {
        if (performance.now() >= until || results.length >= 3) break;
        if (!visible(table) || table.id.length > 200
            || table.closest('nav,footer,[role="dialog"],[role="navigation"]')) continue;
        const cached = loaded(table);
        if (cached) { results.push(cached); continue; }
        const candidate = virtual(table);
        if (!candidate) continue;
        const {total, first, viewport, width, indexAttr} = candidate;
        const kept = new Map(first.map(row => [row.index, row]));
        const capacity = Math.min(rowLimit, Math.floor(4096 / width) - 1);
        let moving = false;
        let chars = first.flatMap(row => row.cells)
            .reduce((sum, cell) => sum + cell.text.length + (cell.href?.length || 0), 0);
        try {
            for (let i=0; i < steps && performance.now() < until; i++) {
                if (kept.size >= capacity || chars >= 180000) break;
                const before = viewport.scrollTop;
                const step = Math.floor(viewport.clientHeight * 0.85);
                viewport.scrollBy({top: step, behavior: 'instant'});
                if (viewport.scrollTop <= before) break;
                await frame();
                const batch = read(table, 0, indexAttr);
                const indices = new Set(batch.map(row => row.index));
                if (!batch.length || indices.size !== batch.length
                    || batch.some(row => (total && row.index > total)
                        || row.cells.length !== width)) break;
                if (batch.some(row => kept.has(row.index)
                    && JSON.stringify(kept.get(row.index).cells) !== JSON.stringify(row.cells))) {
                    moving = false;
                    break;
                }
                // A normal paging grid may also have an overflowing body. Only indexed
                // row replacement is evidence that scrolling actually exposed more rows.
                if (batch.some(row => !kept.has(row.index))) moving = true;
                for (const row of batch) {
                    if (kept.size >= capacity || chars >= 180000) break;
                    if (kept.has(row.index)) continue;
                    kept.set(row.index, row);
                    chars += row.cells.reduce(
                        (sum, cell) => sum + cell.text.length + (cell.href?.length || 0), 0
                    );
                }
                const bottom = viewport.scrollTop + viewport.clientHeight
                    >= viewport.scrollHeight - 1;
                if (bottom || (total && kept.size >= total - 1)) break;
            }
        } finally {
            viewport.scrollTo({top: 0, behavior: 'instant'});
            await frame();
        }
        if (moving) {
            // The end of the loaded extent is not the end of an infinite list.
            results.push({id: table.id, kind: total ? 'aria' : 'data-index',
                total, anchors: first, rows: [...kept.values()]});
        }
    }
    return results;
}"""


def _candidate(snapshot: PageSnapshot) -> bool:
    for node in walk(snapshot.root):
        if not node.rect or not is_table(node):
            continue
        if (
            node.tag == "table"
            and node.attrs.get("id")
            and "dataTable" in node.attrs.get("class", "").split()
        ):
            return True
        if node.attrs.get("aria-rowcount"):
            total = node.attrs.get("aria-rowcount", "")
            if (
                len(total) <= 8
                and total.isascii()
                and total.isdigit()
                and sum(row.rect is not None for row in table_rows(node)) < int(total)
            ):
                return True
        elif node.tag == "table" and any(indexed_window_row(row) for row in table_rows(node)):
            return True
    return False


async def capture_table_rows(
    page: Page, snapshot: PageSnapshot, settings: SettleSettings, deadline: float, *, enabled: bool
) -> PageSnapshot:
    seconds = min(settings.scroll_max_s, deadline - time.monotonic() - 0.5)
    if not enabled or seconds <= 0.15 or not _candidate(snapshot):
        return snapshot
    try:
        async with asyncio.timeout(seconds):
            raw = await run(
                page,
                _SCAN,
                {
                    "time": (seconds - 0.1) * 1000,
                    "steps": settings.virtual_scroll_max_steps,
                    "rowLimit": ROW_LIMIT,
                    "colLimit": COLUMN_LIMIT,
                },
            )
            readings = _READINGS.validate_python(raw)
            root = await asyncio.to_thread(restore_rows, snapshot.root, readings)
            if page.url == snapshot.final_url and root is not snapshot.root:
                return replace(snapshot, root=root)
    except (TimeoutError, Error, ValueError):
        log.debug("Could not capture more rendered table rows", exc_info=True)
    return snapshot
