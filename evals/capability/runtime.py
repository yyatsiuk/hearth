"""Run a pinned CLI in a clean directory and retain only authenticated, isolated evidence."""

import asyncio
import base64
import errno
import json
import os
import signal
import subprocess
import time
from pathlib import Path

from evals.capability import grok, telemetry
from evals.capability.b3_finish import Transcript, TranscriptPaths, finish
from evals.capability.b3_invoke import invoke_capped
from evals.capability.b3_rivals import rival_images
from evals.capability.client_lifetime import guarded
from evals.capability.commands import (
    B3_ARMS,
    CC,
    CX,
    Pins,
    command,
    server,
    settings,
    write_grok_mcp,
)
from evals.capability.grok import GROK
from evals.capability.grok_stream import listed_servers
from evals.capability.invalid import InvalidRun, check_vendor
from evals.capability.inventory import (
    MANIFEST,
    Data,
    HearthStartupError,
    mcp_inventory,
)
from evals.capability.isolation import (
    CLAUDE,
    CODEX,
    OPUS,
    OWNER,
    REPO,
    SONNET,
    Session,
    session,
    subscription,
)
from evals.capability.steps import REQUEST_CAP, request_steps
from evals.capability.tasks import ImagePrompt, Prompt

NO_TOOLS_PREFIX = "Use no tools.\n"
WALL_SECONDS = 300  # The protocol's wall budget for every arm's run.
DOCKER_ARMS = frozenset(arm for arm in B3_ARMS if arm.startswith("cc_"))


def guarded_cwd(cwd: Path) -> None:
    if any(cwd.iterdir()) or cwd.is_relative_to(OWNER / "src") or cwd.is_relative_to(REPO):
        raise InvalidRun("cwd", "agent must start in a new empty folder outside the source tree")


def env_for(s: Session, arm: str) -> dict[str, str]:
    env = dict(s.env)
    if arm.startswith("cx"):
        env["CODEX_ROLLOUT_TRACE_ROOT"] = str(s.root / "trace")
    if arm == "cc_shell" or arm in DOCKER_ARMS:
        endpoint = subprocess.check_output(
            ["docker", "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'],  # noqa: S607
            text=True,
        ).strip()
        if not endpoint.startswith("unix://"):
            raise ValueError("the shell benchmark needs a local Docker socket")
        env["DOCKER_HOST"] = endpoint
    return env


def limit_reached(trace: Path) -> bool:
    for path in trace.glob("*/trace.jsonl"):
        try:
            raw = path.read_bytes()
            if raw.endswith(b"\n") and raw.count(b'"inference_started"') > REQUEST_CAP:
                total, exempt = request_steps(path)
                if total - exempt > REQUEST_CAP:
                    return True
        except (OSError, ValueError, KeyError, TypeError):
            # The live trace can name a payload before the client finishes writing it.
            continue
    return False


def invoke(
    argv: list[str],
    s: Session,
    arm: str,
    *,
    prompt_input: bytes | None = None,
    batch: Path | None = None,
) -> tuple[str, str, float, bool, int]:
    guarded_cwd(s.cwd)
    shell = arm == "cc_shell" or arm in DOCKER_ARMS
    if shell:
        argv = [*argv[:2], "--cidfile", str(s.root / "cid"), *argv[2:]]
    env = env_for(s, arm)
    secret = subscription() if shell else env.get("CLAUDE_CODE_OAUTH_TOKEN", "")
    start = time.monotonic()
    capped = False
    with (
        guarded(argv, batch) as (safe_argv, descriptors),
        subprocess.Popen(  # noqa: S603
            safe_argv,
            pass_fds=descriptors,
            stdin=subprocess.PIPE if shell or prompt_input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=s.cwd,
            env=env,
            start_new_session=True,
        ) as proc,
    ):
        incoming = (secret + "\n").encode() if shell else prompt_input
        try:
            while True:
                try:
                    out, err = proc.communicate(input=incoming, timeout=0.4)
                    break
                except subprocess.TimeoutExpired:
                    incoming = None
                    if time.monotonic() - start >= WALL_SECONDS or limit_reached(s.root / "trace"):
                        capped = True
                        os.killpg(proc.pid, signal.SIGKILL)
                        out, err = proc.communicate()
                        break
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            cid = s.root / "cid"
            if shell and cid.is_file():
                subprocess.run(  # noqa: S603
                    ["docker", "rm", "-f", cid.read_text().strip()],  # noqa: S607
                    capture_output=True,
                    env=env,
                    check=False,
                )
    text, errors = out.decode(errors="replace"), err.decode(errors="replace")
    if secret and (secret in text or secret in errors):
        raise InvalidRun("credential", "credential appeared in client output; run discarded")
    return text, errors, time.monotonic() - start, capped, proc.returncode


def parse_lines(raw: str) -> list[Data]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _image_input(prompt: ImagePrompt) -> bytes:
    source = {
        "type": "base64",
        "media_type": "image/png",
        "data": base64.b64encode(prompt.png).decode("ascii"),
    }
    content = [
        {"type": "image", "source": source},
        {"type": "text", "text": NO_TOOLS_PREFIX + prompt.text},
    ]
    message = {"role": "user", "content": content}
    packet = {"type": "user", "message": message, "parent_tool_use_id": None, "session_id": ""}
    return (json.dumps(packet) + "\n").encode()


def _no_tools(vendor: str, prompt: Prompt, runtime: Path) -> str:
    spec = load_pins(runtime)
    if vendor not in {"gpt", "claude", "opus"}:
        raise ValueError("unknown no-tool vendor")
    claude = vendor != "gpt"
    arm = "cc_none" if claude else "cx_none"
    with session("claude" if vendor == "opus" else vendor) as s:
        if claude:
            argv = [
                str(CLAUDE),
                *(OPUS if arg == SONNET and vendor == "opus" else arg for arg in CC),
                "--restricted",
                "--tools",
                "",
                "--permission-mode",
                "dontAsk",
                "--mcp-config",
                '{"mcpServers":{}}',
            ]
        else:
            argv = [
                str(CODEX),
                *CX,
                "-m",
                spec.model,
                *settings("model_reasoning_effort", spec.effort),
                *settings("web_search", "disabled"),
                "--",
                "-",
            ]
        if isinstance(prompt, ImagePrompt):
            if vendor != "claude":
                raise ValueError("unsupported image reader")
            argv.extend(["--input-format", "stream-json"])
            incoming = _image_input(prompt)
        else:
            incoming = (NO_TOOLS_PREFIX + prompt).encode()
        started = time.monotonic()
        data: Data = {}
        disposition = "unverified"
        try:
            raw, _, _, capped, code = invoke(argv, s, arm, prompt_input=incoming)
            events = parse_lines(raw)
            check_vendor(vendor, events, code, capped)
            data = telemetry.claude(events) if claude else telemetry.codex(events, s.root / "trace")
            validate_no_tools(data, vendor, spec)
            if code or capped or data["call_failed"] or not data["answer"]:
                raise InvalidRun("no-tools", "no-tool invocation failed or returned no answer")
            disposition = "accepted"
            return str(data["answer"])
        finally:
            usage = {
                "vendor": vendor,
                "disposition": disposition,
                "seconds": time.monotonic() - started,
                "total_tokens": data.get("total_tokens"),
                "cost_usd": data.get("cost_usd"),
            }
            with (runtime / "no-tool-usage.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(usage) + "\n")


def no_tools(vendor: str, prompt: Prompt, runtime: Path) -> str:
    try:
        if vendor == "grok":
            return grok.ask(prompt, runtime)
        return _no_tools(vendor, prompt, runtime)
    except InvalidRun:
        raise
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        subprocess.SubprocessError,
        ExceptionGroup,
    ) as exc:
        # Parse and client exceptions can contain model text or credentials.
        raise InvalidRun("no-tools", f"no-tool check failed ({type(exc).__name__})") from None


def validate_no_tools(data: Data, vendor: str, spec: Pins) -> None:
    manifests = json.loads(MANIFEST.read_bytes())
    base = manifests["cc_builtin" if vendor != "gpt" else "cx_builtin"]
    expected = {
        **base,
        "tools": [] if vendor != "gpt" else [tool for tool in base["tools"] if tool != "web__run"],
    }
    if (
        data["catalog"] != expected
        or data["calls"]
        or data.get("code_cells")
        or data.get("orchestration")
    ):
        raise InvalidRun("isolation", "unexpected no-tool catalog or non-zero tool calls")
    if data["model"] != {"claude": SONNET, "opus": OPUS, "gpt": spec.model}[vendor]:
        raise InvalidRun("model", "no-tool model changed")
    if vendor == "gpt" and data.get("effort") != spec.effort:
        raise InvalidRun("effort", "no-tool Codex effort changed")


def load_pins(runtime: Path) -> Pins:
    pin = json.loads((runtime / "pin.json").read_bytes())
    rivals = rival_images(runtime)
    return Pins(
        pin["codex_model"],
        pin["codex_effort"],
        pin["image"],
        pin.get("mode", "live"),
        wigolo_image=pin.get("wigolo_image", ""),
        playwright_image=pin.get("playwright_image", ""),
        # From runtime/pin-rivals.json only; pin.json's digest keys the grades.
        tavily_image=rivals.get("tavily_image", ""),
        pagesift_image=rivals.get("pagesift_image", ""),
    )


def failed_arm(tag: str) -> Data:
    return {
        "valid": True,
        "answer": "",
        "call_failed": True,
        "failure_tag": tag,
        "failure_cause": "arm",
        "budget_hit": False,
    }


def harness_io(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return any(harness_io(e) for e in exc.exceptions)
    return isinstance(exc, OSError) and exc.errno in {
        errno.ENOENT,
        errno.EACCES,
        errno.ENOEXEC,
        errno.ENOTDIR,
        errno.ENOMEM,
        errno.ENOSPC,
        errno.EDQUOT,
        errno.ENFILE,
        errno.EMFILE,
        errno.EROFS,
        errno.EIO,
    }


def check_hearth(runtime: Path, hh: Path, s: Session, arm: str) -> Data | None:
    conf, env = server(runtime, hh), env_for(s, arm)
    start = time.monotonic()
    try:
        asyncio.run(mcp_inventory(conf, env))
    except InvalidRun:
        raise
    except (ExceptionGroup, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        if harness_io(exc):
            raise InvalidRun("MCP inventory", "local I/O failed during MCP startup") from None
        return {
            **telemetry.unavailable_usage(),
            **failed_arm(exc.tag if isinstance(exc, HearthStartupError) else "hearth_mcp_start"),
            "seconds": round(time.monotonic() - start, 3),
        }
    return None


def check_credentials(s: Session, text: str) -> None:
    tokens = json.loads((s.home / ".codex/auth.json").read_bytes()).get("tokens", {})
    if any(t and t in text for t in tokens.values() if isinstance(t, str)):
        raise InvalidRun("credential", "credential in client output; run discarded")


def _vendor(arm: str) -> str:
    if arm == "cc_shell" or arm in DOCKER_ARMS:
        return "docker"
    if arm.startswith("cx"):
        return "gpt"
    if arm.startswith("gk_"):
        return "grok"
    return "claude"


def _check_executable(arm: str, vendor: str, argv: list[str]) -> None:
    host_claude = arm.startswith("cc_") and arm not in DOCKER_ARMS and arm != "cc_shell"
    grok_arm = arm.startswith("gk_") and argv[0] != str(GROK)
    claude_arm = host_claude and argv[0] != str(CLAUDE)
    codex_arm = vendor == "gpt" and argv[0] != str(CODEX)
    docker_arm = (arm == "cc_shell" or arm in DOCKER_ARMS) and argv[0] != "docker"
    if grok_arm or claude_arm or codex_arm or docker_arm:
        raise InvalidRun("executable", "wrong executable")


def _invoke(
    arm: str, vendor: str, argv: list[str], s: Session, prompt: str, path: Path
) -> tuple[str, str, float, bool, int, bool]:
    if vendor != "grok":
        raw, stderr, seconds, cap, code = invoke(argv, s, arm, batch=path.parent.parent)
        return raw, stderr, seconds, cap, code, False
    done = invoke_capped(argv, s, prompt.encode())
    return done.text, done.errors, done.seconds, done.capped, done.code, done.tool_cap


def measure(
    arm: str,
    runtime: Path,
    hh: Path,
    pins: Pins,
    prompt: str,
    path: Path | TranscriptPaths,
    shared: Path | None = None,
) -> Data:
    paths = path if isinstance(path, TranscriptPaths) else TranscriptPaths(path)
    vendor = _vendor(arm)
    with session(vendor) as s:
        if arm == "gk_hearth":
            write_grok_mcp(s.home, runtime, hh)
        servers = listed_servers(s) if vendor == "grok" else None
        argv = command(arm, runtime, hh, pins, prompt, shared)
        _check_executable(arm, vendor, argv)
        if arm == "cx_hearth" and (failure := check_hearth(runtime, hh, s, arm)):
            return failure
        raw, stderr, seconds, cap, code, tool_cap = _invoke(
            arm, vendor, argv, s, prompt, paths.scored
        )
        if vendor == "gpt":
            check_credentials(s, raw + "\n" + stderr)
        events, malformed = telemetry.measured_events(raw)
        folder = shared if vendor == "grok" and shared is not None else s.cwd
        return finish(
            Transcript(
                arm,
                vendor,
                events,
                malformed,
                raw,
                stderr,
                seconds,
                cap,
                code,
                paths.scored,
                pins,
                folder,
                prompt,
                s.root / "trace",
                s.home,
                tool_cap,
                servers,
                invalid_path=paths.invalid,
            )
        )
