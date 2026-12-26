"""Put the lines of a code editor back into one piece of code.

CodeMirror 5 draws every line as a `<pre>` of its own beside its line number. Read as they stand,
a program of forty lines is forty blocks of code with a number between each two.
"""

from dataclasses import replace

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk

_CODE = "CodeMirror-code"
_LINE = "CodeMirror-line"
_BLANK = "\u200b"  # The editor's own mark for a line without text.


def join_editor_lines(snapshot: PageSnapshot) -> PageSnapshot:
    if not any(_CODE in _classes(node) for node in walk(snapshot.root)):
        return snapshot
    root = _joined(snapshot.root)
    return snapshot if root is snapshot.root else replace(snapshot, root=root)


def _joined(node: Node) -> Node:
    if _CODE in _classes(node):
        lines = [
            text_content(line).replace(_BLANK, "")
            for line in walk(node)
            if line.tag == "pre" and _LINE in _classes(line)
        ]
        if len(lines) < 2:
            return node
        text = Node("#text", text="\n".join(lines), rect=node.rect)
        return replace(node, tag="pre", children=(text,))
    return with_children(node, tuple(_joined(child) for child in node.children))


def _classes(node: Node) -> list[str]:
    return node.attrs.get("class", "").split()
