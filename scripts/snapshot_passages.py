"""Project the mixed passages of the selected source tree for the smaller catalog.

Keep complete sections, functions and records in their original files. Select them by
source anchors in the archive so unrelated edits can move them, and fail on drift.
The full catalog uses the archived bytes directly.
"""

import ast
import re
from pathlib import Path

TRAVEL_BENCHMARK = "- **Priced travel offers"


class Text:
    def __init__(self, path: Path) -> None:
        if path.is_symlink():
            raise ValueError(f"Cannot project a symbolic link: {path}")
        self.path = path
        self.text = path.read_bytes().decode("utf-8")

    def _start(self, anchor: str) -> int:
        if not anchor or self.text.count(anchor) != 1:
            raise ValueError(f"{self.path}: expected exactly one {anchor!r}")
        return self.text.index(anchor)

    def replace(self, old: str, new: str = "") -> None:
        self._start(old)
        self.text = self.text.replace(old, new, 1)

    def span(self, first: str, last: str | None, new: str = "") -> None:
        """Replace from the unique first anchor through the closing anchor, inclusive."""
        start = self._start(first)
        end = len(self.text)
        if last is not None:
            pos = self.text.find(last, start + len(first))
            if pos < 0:
                raise ValueError(f"{self.path}: missing {last!r} after {first!r}")
            end = pos + len(last)
        self.text = self.text[:start] + new + self.text[end:]

    def drop_line(self, anchor: str) -> None:
        self.span(anchor, "\n")

    def section(self, title: str) -> None:
        """Remove one Markdown heading and its body, including any child headings."""
        anchor = title + "\n"
        start = self._start(anchor)
        tail = self.text[start + len(anchor) :]
        level = len(title.split(" ", 1)[0])
        stop = re.search(rf"^#{{1,{level}}} ", tail, re.MULTILINE)
        self.text = self.text[:start] + (tail[stop.start() :] if stop else "")

    def bullet(self, first: str) -> str:
        """Return one Markdown list item and its indented continuation lines."""
        start = self._start(first)
        lines = self.text[start:].splitlines(keepends=True)
        end = next(
            (i for i, s in enumerate(lines[1:], 1) if not s.startswith((" ", "\t"))), len(lines)
        )
        return "".join(lines[:end])

    def drop_function(self, name: str) -> None:
        """Remove a top-level Python definition with its decorators and following blank lines."""
        matches = [
            item
            for item in ast.parse(self.text).body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and item.name == name
        ]
        if len(matches) != 1:
            raise ValueError(f"{self.path}: expected one definition of {name!r}")
        node = matches[0]
        first = min([node.lineno, *(entry.lineno for entry in node.decorator_list)]) - 1
        last = node.end_lineno
        assert last is not None
        lines = self.text.splitlines(keepends=True)
        while last < len(lines) and not lines[last].strip():
            last += 1
        self.text = "".join(lines[:first] + lines[last:]).rstrip("\n") + "\n"

    def save(self) -> None:
        self.path.write_bytes(self.text.encode("utf-8"))


def _readme(root: Path) -> None:
    text = Text(root / "README.md")
    text.replace("all fifteen tools", "all fourteen tools")
    text.replace("`crawl_status`, four", "`crawl_status` and four")
    text.span(", and `offers`, an optional", "this set lists.", ".")
    text.replace(", `all` 6,052", "")
    text.save()


def _design(root: Path) -> None:
    text = Text(root / "docs/DESIGN.md")
    text.span("- Optional structured lookups", "kinds are optional).\n")
    text.section("### US car sources")
    text.drop_line("| `offers` |")
    text.replace("all fifteen,", "all fourteen,")
    text.replace("the library tools and `offers` included", "and the library tools included")
    text.span(", and on public questions the", "known tool outside", ". A known tool outside")
    for title in (
        "The offer kinds are optional",
        "Live offers",
        "Travel availability",
        "US car research",
        "Product offers",
        "Job postings",
        "US housing listings",
    ):
        text.section(f"### {title}")
    text.replace("| recovery | offers`", "| recovery`")
    text.drop_line("  offers.py,")
    text.replace("file,\nno core import of an offer kind, and every", "file,\nand every")
    text.save()


def _usage(root: Path) -> None:
    text = Text(root / "docs/USAGE.md")
    text.replace("all fifteen tools, `offers` included (about 6,050)", "all fourteen tools")
    text.replace("and fifteen in the full", "and fourteen in the full")
    text.drop_line("| `offers` |")
    text.section("## Travel availability")
    text.section("## US cars for sale")
    text.save()

    text = Text(root / "docs/CONFIGURATION.md")
    text.replace("all (offers included)", "all")
    text.replace("all fifteen: also", "all fourteen: also")
    text.replace(
        "the four library tools and `offers` | 6,052", "and the four library tools | unmeasured"
    )
    text.span(
        "`offers` is listed only",
        "library too.",
        'Add `--tools all` to a registration or set `[mcp] tools = "all"` for maps, outlines,\n'
        "crawling and the docs library.",
    )
    text.drop_line("Use `hearth offers` from the CLI.")
    text.save()

    text = Text(root / "docs/CONNECTED_BROWSER.md")
    text.span(
        "A product call (`hearth offers",
        "from `[connected_offers_search]` to stop.\n\n",
    )
    text.save()


def travel_reports(root: Path) -> frozenset[str]:
    """Local measurement reports linked from the travel benchmark."""
    entry = Text(root / "docs/BENCHMARKS.md").bullet(TRAVEL_BENCHMARK)
    reports = frozenset("docs/" + p for p in re.findall(r"\]\((evals/[\w.-]+\.md)\)", entry))
    if not reports or any(not (root / path).is_file() for path in reports):
        raise ValueError("Travel benchmark needs links to existing measurement reports")
    return reports


def _benchmarks(root: Path) -> None:
    text = Text(root / "docs/BENCHMARKS.md")
    text.drop_line("| hearth `all` (15) |")
    text.replace(text.bullet(TRAVEL_BENCHMARK))
    text.save()

    # Keep the recorded costs of the catalogs that ship in this tree. The live
    # measurement still accepts all four tool sets.
    text = Text(root / "evals/neutral/results/tool_list.csv")
    for session in ("morning", "afternoon"):
        text.drop_line(f"{session},all,")
    text.save()
    text = Text(root / "evals/neutral/fixed_cost.py")
    text.replace(
        '        session = "morning" if ',
        '        if name == "all" and not any(key[1] == name for key in totals):\n'
        '            continue\n        session = "morning" if ',
    )
    text.save()
    text = Text(root / "evals/neutral/README.md")
    text.replace("for `small` and\n`all`, and", "for `small`,\nand")
    text.save()

    text = Text(root / "evals/real-tasks/README.md")
    text.replace("checkout; only `all` lists `offers`.", "checkout.")
    text.save()


def _prompts(root: Path) -> None:
    text = Text(root / "evals/tool-calls/prompts.yaml")
    text.span(
        "# listing should pick,",
        "no person, street address or ZIP.\n",
        "# listing should pick and `needs` the arguments the call must carry.\n",
    )
    # Keep new core prompts even if they are added among the optional ones.
    records = re.split(r"(?m)(?=^- id: )", text.text)
    core = [record for record in records if "\n  expected: offers\n" not in record]
    if len(core) == len(records):
        raise ValueError(f"{text.path}: expected optional prompts")
    text.text = "".join(core).rstrip() + "\n"
    text.save()

    text = Text(root / "evals/tools/tool_call_checks.py")
    text.span(
        "for changes, the job id",
        "Nothing is fetched.",
        "for changes and the job id for crawl_status.\nNothing is fetched.",
    )
    text.drop_line("from hearth.availability.query import ")
    text.replace(
        "from hearth.daemon import offer_tools, tool_registry",
        "from hearth.daemon import tool_registry",
    )
    text.span(
        "from hearth.daemon.offer_car_plan import ",
        "from hearth.daemon.offer_products import product_query\n",
    )
    text.drop_line("from hearth.offers import ")
    text.drop_function("_offer_problem")
    text.replace('        if name == "offers":\n            return _offer_problem(arguments)\n')
    text.save()


def _catalog_tests(root: Path) -> None:
    tests = root / "tests/unit"
    text = Text(tests / "test_client_start.py")
    text.replace('"hearth.mcp_server", "hearth.cars", "hearth.availability"', '"hearth.mcp_server"')
    text.span('        "hearth.availability",\n', '        "hearth.cars.registry",\n')
    text.replace("len(catalog('all').tools) == 15", "len(catalog('all').tools) == 14")
    text.save()

    text = Text(tests / "test_session_follows_install.py")
    for name in ("tools", "before"):
        text.replace(f"len({name}) == 15", f"len({name}) == 14")
    text.save()

    text = Text(tests / "test_tool_sets.py")
    text.replace("import json\n")
    text.replace("len(before) == 15", "len(before) == 14")
    text.drop_line('    assert "offers" in {tool')
    text.drop_line('    assert {"availability", "cars"}')
    text.replace('assert "offers" in unlisted', 'assert "library_list" in unlisted')
    text.drop_function("test_offers_schema_keeps_one_set_of_shared_fields_within_budget")
    text.drop_function("test_offers_aliases_obey_the_connection_tool_set")
    text.save()

    text = Text(tests / "test_caller_hints.py")
    text.drop_line("from hearth.daemon.offer_home_check import ")
    text.replace("assert not re.search(\n            r", "assert not re.search(r")
    text.replace('hint.replace("home_check", "")\n        )', "hint)")
    text.replace('line.replace("home_check", "")', "line")
    text.replace("def test_data_offer_and_map_hints", "def test_data_and_map_hints")
    text.span('\n    with replying(surface, "offers")', "str(exc.value))\n")
    text.span(
        '        "engine/job_board_line daemon/offer_jobs', 'offers/train offers/car_rental",\n'
    )
    text.save()


def _reader_tests(root: Path) -> None:
    tests = root / "tests/unit"
    text = Text(tests / "test_connected_check.py")
    text.drop_function(
        "test_the_product_call_opt_in_leaves_the_fingerprint_as_older_code_computes_it"
    )
    text.save()
    text = Text(tests / "test_connected_shop_catalog.py")
    text.drop_function("test_a_product_call_reads_only_an_opted_in_shops_own_search")
    text.save()

    text = Text(tests / "engine/test_own_place.py")
    text.span("from hearth.products.join import ", "from hearth.products.shops import SHOPS\n")
    text.replace("    TARGET_SEARCH,\n")
    text.drop_function("test_search_cards_name_no_store_in_rows")
    text.save()
    text = Text(root / "tests/support/own_place_pages.py")
    text.span("TARGET_SEARCH = (\n", ")\n\n")
    text.save()

    text = Text(tests / "engine/test_job_board_line.py")
    text.replace("from datetime import UTC, datetime\n\n")
    text.replace("import board_line, with_pointer", "import board_line")
    text.replace("from hearth.models import Document\n")
    text.replace(
        "test_a_board_front_page_names_the_call_that_reads_it_in_full",
        "test_a_board_front_page_counts_the_visible_rows",
    )
    text.span("    document = Document(\n", "assert with_pointer(named, tool=True) == named\n")
    text.save()


def _repository_rules(root: Path) -> None:
    text = Text(root / "tests/unit/test_repo_rules.py")
    text.replace('startswith(("docs/evals/", "evals/cars/"))', 'startswith("docs/evals/")')
    text.span("# The priced-offer kinds", "OFFER_MODULE_PREFIX,\n    )\n\n\n")
    text.replace("DESIGN.md#live-offers", "DESIGN.md#output")
    text.save()


def project(root: Path) -> None:
    """Project mixed docs, evaluation data, and tests in the already exported tree."""
    _readme(root)
    _design(root)
    _usage(root)
    _benchmarks(root)
    _prompts(root)
    _catalog_tests(root)
    _reader_tests(root)
    _repository_rules(root)
