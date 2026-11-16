"""Map PDF user space (origin bottom left, unrotated) to top-left page coordinates."""

from dataclasses import dataclass

Bbox = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Frame:
    """The visible page box and its clockwise rotation in quarter turns."""

    left: float
    bottom: float
    right: float
    top: float
    turns: int = 0

    @property
    def width(self) -> float:
        across = self.right - self.left
        return across if self.turns % 2 == 0 else self.top - self.bottom

    @property
    def height(self) -> float:
        tall = self.top - self.bottom
        return tall if self.turns % 2 == 0 else self.right - self.left

    def point(self, x: float, y: float) -> tuple[float, float]:
        u, v = x - self.left, self.top - y
        if self.turns == 1:
            return self.top - self.bottom - v, u
        if self.turns == 2:
            return self.right - self.left - u, self.top - self.bottom - v
        if self.turns == 3:
            return v, self.right - self.left - u
        return u, v

    def vector(self, dx: float, dy: float) -> tuple[float, float]:
        u, v = dx, -dy
        if self.turns == 1:
            return -v, u
        if self.turns == 2:
            return -u, -v
        if self.turns == 3:
            return v, -u
        return u, v

    def box(self, x0: float, y0: float, x1: float, y1: float) -> Bbox:
        if not self.turns:  # The common case, kept cheap: it runs once per character.
            return x0 - self.left, self.top - y1, x1 - self.left, self.top - y0
        ax, ay = self.point(x0, y0)
        bx, by = self.point(x1, y1)
        return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)

    def outside(self, box: Bbox) -> bool:
        return box[2] < 0 or box[3] < 0 or box[0] > self.width or box[1] > self.height
