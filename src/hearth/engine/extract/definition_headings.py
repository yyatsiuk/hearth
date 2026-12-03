"""Heading levels for signatures paired with descriptions in HTML definition lists."""

from hearth.engine.content import ContentNode, plain
from hearth.text.reference_names import declared_name

type Definition = tuple[int, tuple[ContentNode, ...]]


def _signature(term: ContentNode) -> bool:
    text = plain(term).strip()
    code = any(c.tag == "code" and plain(c).strip() == text for c in term.children)
    return bool(declared_name(text, code=code))


def definition_headings(root: ContentNode) -> dict[int, Definition]:
    headings: dict[int, Definition] = {}

    def visit(node: ContentNode, level: int) -> int:
        if node.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            return int(node.tag[1])
        if node.tag == "dl":
            entries(node, level)
        else:
            for child in node.children:
                level = visit(child, level)
        return level

    def entries(group: ContentNode, parent: int) -> None:
        terms: list[ContentNode] = []
        level = parent
        for child in group.children:
            if child.tag == "dt":
                terms.append(child)
            elif child.tag == "dd":
                if terms:
                    level = parent
                    if any(_signature(term) for term in terms):
                        level = min(6, max(parent, 1) + 1)
                        # All terms introduce this one description. Print their signatures
                        # together in one heading so every name addresses the same prose.
                        headings[id(terms[0])] = (level, tuple(terms))
                        for alias in terms[1:]:
                            headings[id(alias)] = (level, ())
                    terms.clear()
                visit(child, level)
            elif child.tag == "div":
                # HTML permits a wrapper around each term/description group.
                entries(child, parent)
                terms.clear()

    visit(root, 0)
    return headings
