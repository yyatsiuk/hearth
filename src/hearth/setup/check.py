"""One result in a doctor report."""

from hearth.models import Frozen


class Check(Frozen):
    name: str
    passed: bool
    detail: str
    warning: bool = False
