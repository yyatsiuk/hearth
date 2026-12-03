"""Robots policy values with RFC 9309 wildcard, end-anchor and longest-match semantics."""

import math
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from urllib.parse import quote, urlsplit


@dataclass(frozen=True)
class Rule:
    allow: bool
    path: str


@dataclass(frozen=True)
class Group:
    agents: tuple[str, ...]
    rules: tuple[Rule, ...]
    delay: float | None = None


def _normal_path(value: str, *, pattern: bool = False) -> str:
    def unreserved(match: re.Match[str]) -> str:
        char = chr(int(match[0][1:], 16))
        return char if char.isascii() and (char.isalnum() or char in "-._~") else match[0].upper()

    value = re.sub(r"%[0-9a-fA-F]{2}", unreserved, value)
    return quote(value, safe="/%?=;&,:@+-._~" + ("*" if pattern else ""))


@dataclass(frozen=True)
class RobotsPolicy:
    groups: tuple[Group, ...] = ()
    error: str | None = None

    def _matching_groups(self, agent: str) -> tuple[Group, ...]:
        specific = tuple(
            group
            for group in self.groups
            if any(name != "*" and name.lower() in agent.lower() for name in group.agents)
        )
        return specific or tuple(group for group in self.groups if "*" in group.agents)

    def crawl_delay(self, agent: str) -> float | None:
        # Combined matching groups must respect every stated pacing floor.
        return max(
            (group.delay for group in self._matching_groups(agent) if group.delay is not None),
            default=None,
        )

    def can_fetch(self, agent: str, url: str) -> bool:
        if self.error:
            return False
        groups = self._matching_groups(agent)
        parsed = urlsplit(url)
        target = _normal_path(parsed.path + ("?" + parsed.query if parsed.query else ""))
        matches: list[tuple[int, bool]] = []
        for group in groups:
            for rule in group.rules:
                if not rule.path:
                    continue
                anchored = rule.path.endswith("$")
                pattern = _normal_path(rule.path[:-1] if anchored else rule.path, pattern=True)
                # fnmatch's atomic wildcard groups avoid regex backtracking on hostile rules.
                glob = pattern.replace("?", "[?]") + ("" if anchored else "*")
                if fnmatchcase(target, glob):
                    matches.append((len(pattern.replace("*", "")), rule.allow))
        return max(matches, default=(0, True))[1]  # Allow wins equal-specificity ties.


def parse_robots(text: str) -> RobotsPolicy:
    groups: list[Group] = []
    agents: list[str] = []
    rules: list[Rule] = []
    delay: float | None = None
    has_directives = False
    for raw in text.splitlines():
        key, separator, value = raw.split("#", 1)[0].partition(":")
        if not separator:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if has_directives:
                groups.append(Group(tuple(agents), tuple(rules), delay))
                agents, rules, delay, has_directives = [], [], None, False
            if value:
                agents.append(value.lower())
        elif agents and key in ("allow", "disallow"):
            has_directives = True
            rules.append(Rule(key == "allow", value))
        elif agents and key == "crawl-delay":
            has_directives = True
            try:
                parsed = float(value)
            except ValueError:
                continue
            if math.isfinite(parsed) and parsed >= 0:
                delay = max(delay or 0, parsed)
    if agents:
        groups.append(Group(tuple(agents), tuple(rules), delay))
    return RobotsPolicy(tuple(groups))
