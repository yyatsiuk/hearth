"""Give the records of a parsed XML list one form for each repeated child element."""

from hearth.answers.data.tree import Data


def harmonized(value: Data) -> Data:
    """A child that repeats in some records becomes a list in all of them.

    The XML reader keeps a lone child as a value and repeated children as a list, so an
    arXiv entry with one author had `author.name` while the others had `author`.
    """
    if isinstance(value, dict):
        return {key: harmonized(child) for key, child in value.items()}
    if not isinstance(value, list):
        return value
    items = [harmonized(item) for item in value]
    listed = {
        key
        for item in items
        if isinstance(item, dict)
        for key, child in item.items()
        if isinstance(child, list)
    }
    if not listed:
        return items
    return [
        {
            key: [child] if key in listed and not isinstance(child, list) else child
            for key, child in item.items()
        }
        if isinstance(item, dict)
        else item
        for item in items
    ]
