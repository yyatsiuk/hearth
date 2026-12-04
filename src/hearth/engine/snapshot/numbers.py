"""A numeric DOM reading preserved with its backend node."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NumberReading:
    node_id: int
    text: str
    warning: str
