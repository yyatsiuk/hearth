"""Only the headed browser recorded for an abandoned connected fixture is selected."""

from pathlib import Path

from tests.support.connected_chrome_sweep import fixture_launch, recorded_orphan

APP = "/opt/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
NONCE = "e4054112ee8270e243437f09ab91ebc5"
ROOT = "/tmp/ht-run-abc12345/hcw-deadbeef/chrome-hcw-deadbeef"


def test_select_abandoned_fixture_pids_from_commands_and_live_owners() -> None:
    args = [
        APP,
        f"--user-data-dir={ROOT}",
        "--remote-debugging-port=0",
        "--no-startup-window",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-component-update",
        "--use-mock-keychain",
        f"--hearth-fixture-instance={NONCE}",
    ]
    alias = [arg.replace("=/tmp/", "=/private/tmp/") for arg in args]
    live_owners = {901}

    def record(pid: int) -> dict[str, object]:
        return {"pid": pid, "nonce": NONCE}

    cases = [
        (11, APP, args, 900, record(11)),
        (12, APP, alias, 902, record(12)),
        (13, APP, args, 901, record(13)),  # Concurrent pytest run.
        (14, APP, args, 900, record(13)),  # Independent browser reused the profile.
        (15, APP, [*args[:-1], "--hearth-fixture-instance=" + "1" * 32], 900, record(15)),
        (16, APP, args[:-1], 900, record(16)),
        (17, APP, args, None, record(17)),
        (18, APP, args, 900, {}),
        (19, APP + " Helper", [*args, "--type=renderer"], 900, record(19)),
        (20, APP.replace(" for Testing", ""), args, 900, record(20)),
        (21, "/bin/sh", ["/bin/sh", "-c", " ".join(args)], 900, record(21)),
        (22, APP, [*args, "--type=gpu-process"], 900, record(22)),
        (23, APP, [*args, "--user-data-dir=/other/profile"], 900, record(23)),
        (
            24,
            APP,
            [APP, f"--user-data-dir={ROOT}", "--headless", "--remote-debugging-pipe"],
            900,
            record(24),
        ),
        (25, APP, [APP, "--user-data-dir=/opt" + ROOT, *args[2:]], 900, record(25)),
        (
            26,
            APP,
            [APP, "--user-data-dir=" + ROOT.replace("chrome-hcw-deadbeef", "Default"), *args[2:]],
            900,
            record(26),
        ),
        (27, APP, args, False, record(27)),
        (28, APP, [*args, args[-1]], 900, record(28)),
    ]
    assert {
        pid
        for pid, exe, argv, owner, marker in cases
        if recorded_orphan(pid, fixture_launch(exe, argv), owner, marker, live_owners)
    } == {11, 12}
    assert (
        fixture_launch(APP, args) == fixture_launch(APP, alias) == (Path("/private" + ROOT), NONCE)
    )
