"""Install a fixture's scripted public read on its engine's ladder."""

from abc import abstractmethod
from typing import Any

from hearth.engine import Engine
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions


class ScriptedPublicEngine(Engine):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.public.read = self.read_public  # type: ignore[method-assign]

    @abstractmethod
    async def read_public(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult: ...
