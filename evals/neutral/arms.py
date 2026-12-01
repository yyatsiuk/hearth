"""One MCP configuration per arm. The real runs share an isolated reader cache."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from evals.neutral.sample import KIT, external

DEFAULT_ARMS = ("hearth", "builtin", "oss", "firecrawl", "tavily", "none")
HEARTH_SETS = ("core", "small", "research", "all")
ARM_HELP = {
    "hearth": "every hearth MCP tool; hearth executable and Docker running SearXNG",
    "builtin": "Claude Code WebSearch and WebFetch",
    "oss": "uvx launches mcp-server-fetch and duckduckgo-mcp-server",
    "firecrawl": "hosted keyless Firecrawl MCP endpoint and its daily allowance",
    "tavily": "npx launches tavily-mcp@0.2.22; --tavily-key-file and available credits",
    "none": "Claude Code only, no tools",
    **{f"hearth_{s}": f"hearth --tools {s}; same requirements as hearth" for s in HEARTH_SETS[:-1]},
}
MODEL = "claude-sonnet-5-5"


def tool_flags(arm: str) -> list[str]:
    if arm == "none":
        return ["--tools", ""]
    if arm == "builtin":
        return ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
    allowed = {
        "oss": "mcp__fetch,mcp__ddg",
        "tavily": "mcp__tavily",
        "firecrawl": "mcp__firecrawl__firecrawl_search,mcp__firecrawl__firecrawl_scrape",
    }.get(arm, "mcp__hearth")
    return ["--tools", "", "--allowedTools", allowed]


@dataclass(frozen=True)
class Runtime:
    claude: str
    model: str
    hearth: str
    hearth_args: tuple[str, ...]
    search_url: str
    key_file: Path | None

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "Runtime":
        return cls(
            args.claude,
            args.model,
            args.hearth,
            tuple(shlex.split(args.hearth_args)),
            args.searxng_url,
            args.tavily_key_file,
        )

    def settings_id(self) -> str:
        # A checkpoint can grow from six arms to four unrestricted arms, on the same setup.
        settings = (self.claude, self.model, self.hearth, self.hearth_args, self.search_url)
        return hashlib.sha256(json.dumps(settings).encode()).hexdigest()

    def requirements(self, arm: str) -> dict[str, bool]:
        bins = [self.claude]
        if arm.startswith("hearth"):
            bins.append(self.hearth)
        elif arm == "oss":
            bins.append("uvx")
        elif arm == "tavily":
            bins.append("npx")
        checks = {cmd: shutil.which(cmd) is not None for cmd in bins}
        if arm == "tavily":
            checks["key file"] = self.key_file is not None and self.key_file.is_file()
        return checks

    def servers(self, arm: str, home: Path) -> dict[str, object]:
        if arm.startswith("hearth"):
            args = (
                self.hearth_args
                if arm == "hearth"
                else ("mcp", "--tools", arm.removeprefix("hearth_"))
            )
            return {
                "hearth": {
                    "command": self.hearth,
                    "args": args,
                    "env": {
                        "HEARTH_HOME": str(home),
                        "HEARTH_SEARCH__SEARXNG_URL": self.search_url,
                    },
                }
            }
        if arm == "oss":
            return {
                "fetch": {"command": "uvx", "args": ["mcp-server-fetch"]},
                "ddg": {"command": "uvx", "args": ["duckduckgo-mcp-server"]},
            }
        if arm == "firecrawl":
            return {"firecrawl": {"type": "http", "url": "https://mcp.firecrawl.dev/v2/mcp"}}
        if arm == "tavily":
            if self.key_file is None:
                raise ValueError("tavily requires --tavily-key-file")
            # Only a live Tavily run reads the key, into a mode-0600 temporary MCP config.
            key = self.key_file.read_text(encoding="utf-8").strip()
            if not key:
                raise ValueError("empty Tavily key file")
            return {
                "tavily": {
                    "command": "npx",
                    "args": ["-y", "tavily-mcp@0.2.22"],
                    "env": {"TAVILY_API_KEY": key},
                }
            }
        return {}


def add_runtime_options(parser: argparse.ArgumentParser) -> None:
    default_claude = (
        os.getenv("HEARTH_JUDGE_CLAUDE") or os.getenv("CLAUDE_CODE_EXECPATH") or "claude"
    )
    parser.add_argument("--claude", default=default_claude, help="Claude Code executable (on PATH)")
    parser.add_argument("--model", default=MODEL, help=f"answering and grading model ({MODEL})")
    parser.add_argument(
        "--hearth",
        default=os.getenv("NEUTRAL_HEARTH", str(KIT.parents[1] / ".venv/bin/hearth")),
        help="hearth executable (NEUTRAL_HEARTH or checkout .venv)",
    )
    parser.add_argument(
        "--hearth-args",
        default=os.getenv("NEUTRAL_HEARTH_ARGS", "mcp --tools all"),
        help="full-arm server arguments; pass 'mcp' for builds without --tools",
    )
    parser.add_argument(
        "--searxng-url",
        default=os.getenv("HEARTH_SEARCH__SEARXNG_URL", "http://127.0.0.1:8081"),
        help="SearXNG endpoint for hearth search",
    )
    parser.add_argument(
        "--tavily-key-file",
        type=Path,
        default=os.getenv("TAVILY_KEY_FILE"),
        help="read a key only during a live Tavily run (or set TAVILY_KEY_FILE)",
    )


def clean_env() -> dict[str, str]:
    # Keep Claude CLI authentication and machine policy, isolate reader settings and credentials.
    return {
        k: v
        for k, v in os.environ.items()
        if (
            not k.startswith(("CLAUDE", "HEARTH_"))
            or k in {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "HEARTH_POLICY_FILE"}
        )
        and k
        not in {
            "TAVILY_API_KEY",
            "TAVILY_KEY_FILE",
            "FIRECRAWL_API_KEY",
            "GH_TOKEN",
            "GITHUB_TOKEN",
        }
    }


def prepare_home(path: Path) -> Path:
    home = external(path)
    home.mkdir(parents=True, exist_ok=True)
    marker = home / ".neutral-eval"
    if (home / "config.toml").exists() or (home / "passes.json").exists():
        raise ValueError("the benchmark needs a hearth home without credentials or configuration")
    if not marker.is_file() and any(home.iterdir()):
        raise ValueError("choose an empty directory for the benchmark's hearth home")
    marker.touch(exist_ok=True)
    return home


@contextmanager
def configs(runtime: Runtime, arms: Sequence[str], home: Path) -> Iterator[dict[str, str]]:
    has_hearth = any(a.startswith("hearth") for a in arms)
    if has_hearth:
        home = prepare_home(home)
    with tempfile.TemporaryDirectory(prefix="neutral-mcp-") as tmp:
        paths = {}
        for arm in arms:
            with tempfile.NamedTemporaryFile(mode="w", dir=tmp, delete=False) as config:
                json.dump({"mcpServers": runtime.servers(arm, home)}, config)
                paths[arm] = config.name
        try:
            yield paths
        finally:
            if has_hearth:
                subprocess.run(  # noqa: S603
                    [runtime.hearth, "daemon", "stop"],
                    env={
                        **clean_env(),
                        "HEARTH_HOME": str(home),
                        "HEARTH_SEARCH__SEARXNG_URL": runtime.search_url,
                    },
                    capture_output=True,
                    check=False,
                )
