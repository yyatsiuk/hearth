"""Instrument only the disposable assets before the normal installer fingerprints them."""

import json
import shutil
from pathlib import Path


def _replace_once(script: str, original: str, replacement: str) -> str:
    if script.count(original) != 1:
        raise ValueError(f"Connected worker trace point changed: {original}")
    return script.replace(original, replacement)


def traced_assets(source: Path, destination: Path) -> Path:
    """Reinstalls and legacy-worker fixtures copy from this same instrumented package."""
    shutil.copytree(source, destination)
    module = "fixture-worker-trace.js"
    shutil.copyfile(Path(__file__).with_name(module), destination / module)
    manifest = json.loads((destination / "manifest.json").read_bytes())
    worker = destination / manifest["background"]["service_worker"]
    script = worker.read_text()
    script = _replace_once(
        script,
        "const loaded = build =>",
        "const fixtureTrace = traceWorker(runningBuild, manifestBuild);\nconst loaded = build =>",
    )
    condition = "if (!read && ticket && !loaded(message.build) && message.build !== attemptedBuild)"
    script = _replace_once(
        script,
        condition,
        "fixtureTrace.decision(message.build, attemptedBuild, Boolean(read), Boolean(ticket), "
        f"loaded(message.build));\n    {condition}",
    )
    script = _replace_once(
        script,
        "chrome.runtime.reload();",
        "fixtureTrace.reload(message.build, attemptedBuild);\n      chrome.runtime.reload();",
    )
    notice = "updateNotice = attemptedBuild && attemptedBuild === staged && !loaded(attemptedBuild)"
    script = _replace_once(
        script,
        notice,
        "fixtureTrace.notice(staged, attemptedBuild, loaded(staged));\n  " + notice,
    )
    script = _replace_once(
        script,
        "chrome.debugger.onDetach.addListener(source => {",
        "chrome.debugger.onDetach.addListener((source, reason) => {\n"
        "  traceOwnedTab('debugger_detach', source.tabId, reason, Boolean(read?.closing));",
    )
    script = _replace_once(
        script,
        "if (source === port) source.postMessage(result);",
        "traceOwnedTab('read_result', current.tabId, result.reason ?? result.type);\n"
        "    if (source === port) source.postMessage(result);",
    )
    worker.write_text(f"import {{traceWorker, traceOwnedTab}} from './{module}';\n" + script)
    owned = destination / "owned-tab.js"
    script = _replace_once(
        owned.read_text(),
        "this.tabId = tab.id;",
        "this.tabId = tab.id;\n    traceOwnedTab('owned_tab_created', tab.id, 'owned_read');",
    )
    script = _replace_once(
        script,
        "this.reason ??= reason;",
        "if (!this.reason) traceOwnedTab('read_cancel', this.tabId, reason, "
        "Boolean(this.closing));\n"
        "    this.reason ??= reason;",
    )
    script = _replace_once(
        script,
        "async function removeTab(id)",
        "async function removeTab(id, reason = 'owned_read_cleanup')",
    )
    script = _replace_once(
        script,
        "await removeTab(ownedTabId);",
        "await removeTab(ownedTabId, 'journal_cleanup');",
    )
    script = _replace_once(
        script,
        "await chrome.tabs.remove(id);",
        "traceOwnedTab('tab_remove_requested', id, reason);\n    await chrome.tabs.remove(id);",
    )
    owned.write_text(f"import {{traceOwnedTab}} from './{module}';\n" + script)
    return destination
