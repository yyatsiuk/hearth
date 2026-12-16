import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from evals.capability import container_lease, containers
from evals.capability.egress_proxy import endpoint, public_address


@pytest.mark.parametrize(
    "address",
    [
        "0.0.0.0",
        "127.0.0.1",
        "10.55.0.1",
        "172.30.0.1",
        "192.168.65.254",
        "100.64.0.1",
        "169.254.169.254",
        "224.0.0.1",
        "8.8.8.8",
    ],
)
def test_proxy_rejects_nonpublic_gateway_and_mixed_dns(monkeypatch, address):
    monkeypatch.setattr("socket.gethostbyname_ex", lambda host: (host, [], ["1.1.1.1", address]))
    with pytest.raises(ValueError, match="non-public"):
        public_address("test.example", 443, {"8.8.8.8"})


def test_proxy_dials_validated_address_and_rejects_host_aliases(monkeypatch):
    monkeypatch.setattr("socket.gethostbyname_ex", lambda h: (h, [], ["1.1.1.1"]))
    assert public_address("public.example", 443, set()) == "1.1.1.1"
    with pytest.raises(ValueError, match="Docker"):
        public_address("hOsT.DoCkEr.InTeRnAl.", 443, set())
    with pytest.raises(ValueError, match="HTTPS"):
        endpoint("example.com:9222", True)
    with pytest.raises(ValueError, match="authority"):
        endpoint("http://public.example@host.docker.internal/", False)


def test_search_pin_fails_on_changed_settings_or_image(tmp_path, monkeypatch):
    (tmp_path / "searxng").mkdir()
    settings = tmp_path / "searxng/settings.yml"
    settings.write_text("one", encoding="utf-8")
    (tmp_path / "compose.yaml").write_text(
        "services: {searxng: {image: 'searxng/searxng:test'}}", encoding="utf-8"
    )
    digest = "searxng/searxng@sha256:" + "3" * 64
    monkeypatch.setattr(containers, "docker", lambda *args: f'["{digest}"]')
    pin = containers.search_pin(tmp_path)
    containers.verify_search_pin(tmp_path, pin)
    settings.write_text("two", encoding="utf-8")
    with pytest.raises(ValueError, match="settings_sha256"):
        containers.verify_search_pin(tmp_path, pin)
    settings.write_text("one", encoding="utf-8")
    digest = "searxng/searxng@sha256:" + "4" * 64
    with pytest.raises(ValueError, match="image_digest"):
        containers.verify_search_pin(tmp_path, pin)


@pytest.mark.slow
def test_shell_image_cannot_reach_host_and_can_read_public_https(tmp_path):
    if (
        not shutil.which("docker")
        or subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=15,
            check=False,
        ).returncode
    ):
        pytest.skip("local Docker daemon unavailable")
    container_lease.local_docker()
    image = containers.SHELL_TAG
    built_here = False
    if not containers.docker("image", "ls", "--quiet", image):
        # CI may have Docker without the release image. Only the Dockerfile is build context.
        image = f"capbench-test-{uuid4().hex}"
        with Path(containers.HERE / "Dockerfile").open("rb") as source:
            subprocess.run(["docker", "build", "-t", image, "-"], stdin=source, check=True)
        built_here = True
    try:
        assert (
            containers.docker("image", "inspect", image, "--format", "{{.Config.WorkingDir}}")
            == "/work"
        )
        with container_lease.service_lease(tmp_path) as token:
            name = containers.shell_network(image, token)
            assert (
                containers.docker("network", "inspect", name, "--format", "{{.Internal}}") == "true"
            )
    finally:
        if built_here:
            containers.docker("image", "rm", image)


@pytest.mark.parametrize("legacy", [False, True])
def test_lease_recovery_removes_interrupted_arm_first_and_keeps_other_batch(
    tmp_path, monkeypatch, legacy
):
    owner = tmp_path / "owner"
    other = tmp_path / "other"
    owner.mkdir()
    other.mkdir()
    token = uuid4().hex
    container_lease.persist(owner, token, "test-daemon")
    marker = owner / "docker-lease.json"
    if legacy:
        old = json.loads(marker.read_bytes())
        del old["pid"]
        marker.write_text(json.dumps(old), encoding="utf-8")
    else:
        monkeypatch.setattr(container_lease, "pid_exists", lambda pid: False)
    suffix = "" if legacy else f"-{token}"
    label = f"label={container_lease.LABEL}={token}"
    arm, search, net = ("a" * 64, "b" * 64, "c" * 64)
    operations = []

    def fake_docker(*args):
        operations.append(args)
        if args[0] == "info":
            return "test-daemon"
        if args[0] == "ps":
            assert label in args
            return f"{arm} capbench-arm-{token}\n{search} capbench-searxng{suffix}"
        if args[:2] == ("network", "ls"):
            assert label in args
            return f"{net} capbench-shell-{token}"
        return ""

    monkeypatch.setattr(container_lease, "local_docker", Mock())
    monkeypatch.setattr(container_lease, "docker", fake_docker)
    # Copying another batch's files must never grant ownership of its containers.
    (other / "docker-lease.json").write_bytes((owner / "docker-lease.json").read_bytes())
    with pytest.raises(ValueError, match="does not belong"):
        container_lease.recover_services(other)
    assert not operations

    with container_lease.service_lease(owner) as fresh:
        assert fresh != token
        assert (
            json.loads((owner / "docker-lease.json").read_text(encoding="utf-8"))["token"] == fresh
        )
        assert ("rm", "--force", "--volumes", arm) in operations
        assert operations.index(("rm", "--force", "--volumes", search)) < operations.index(
            ("network", "rm", net)
        )
        # Fresh invocation never created any resources.
        monkeypatch.setattr(
            container_lease, "docker", lambda *args: "test-daemon" if args[0] == "info" else ""
        )
    assert not (owner / "docker-lease.json").exists()


def test_live_lease_cannot_be_reaped_or_replaced_even_without_batch_lock(tmp_path, monkeypatch):
    marker = tmp_path / "docker-lease.json"
    container_lease.persist(tmp_path, uuid4().hex, "fixture")
    record = json.loads(marker.read_bytes())
    assert record["pid"] == os.getpid()
    record["pid"] = os.getppid()
    marker.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(container_lease, "docker", lambda *_: pytest.fail("touched live lease"))
    container_lease.recover(tmp_path)
    with pytest.raises(BlockingIOError), container_lease.service_lease(tmp_path):
        pytest.fail("overwrote a live lease")
    assert json.loads(marker.read_bytes()) == record


def test_two_search_services_use_their_own_docker_assigned_loopback_ports(tmp_path, monkeypatch):
    (tmp_path / "searxng").mkdir()
    (tmp_path / "searxng/settings.yml").touch()
    ports = iter(["41001", "41002"])
    names = set()
    connection = Mock()
    connection.return_value.getresponse.return_value.status = 200
    monkeypatch.setattr(containers.http.client, "HTTPConnection", connection)
    monkeypatch.setattr(containers, "verify_search_pin", lambda *_: None)

    def fake_docker(*args):
        if args[0] == "create":
            assert args[args.index("--publish") + 1] == "127.0.0.1::8080"
            name = args[args.index("--name") + 1]
            assert name not in names
            names.add(name)
            return name
        if "{{json .NetworkSettings.Ports}}" in args:
            assert args[-1] in names
            return json.dumps({"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": next(ports)}]})
        return "fixture"

    monkeypatch.setattr(containers, "docker", fake_docker)
    pins = {"searxng_image_digest": "fixture", "searxng_settings_sha256": "fixture"}
    for port in (41001, 41002):
        token = uuid4().hex
        url = containers.start_search(token, tmp_path, pins)
        assert f"capbench-searxng-{token}" in names
        assert url == f"http://127.0.0.1:{port}"
        connection.assert_called_with("127.0.0.1", port, timeout=3)


def test_foreign_search_name_conflict_never_triggers_deletion(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(container_lease, "local_docker", Mock())

    def fake_docker(*args):
        calls.append(args)
        if args[0] == "create":
            raise ValueError("name /capbench-searxng is already in use")
        # Docker's exact label filter returns nothing for the foreign container.
        return ""

    monkeypatch.setattr(container_lease, "docker", fake_docker)
    monkeypatch.setattr(containers, "docker", fake_docker)
    with (
        pytest.raises(ValueError, match="already in use"),
        container_lease.service_lease(tmp_path) as token,
    ):
        containers.container(token, "capbench-searxng", "image")
    assert not any("rm" in args for args in calls)


def test_a_benchmark_network_takes_its_own_subnet_and_skips_taken_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def docker(*args: str, **_kwargs: object) -> str:
        calls.append(args)
        if len(calls) == 1:
            raise ValueError(
                "Docker network failed: Pool overlaps with other one on this address space"
            )
        return ""

    monkeypatch.setattr(containers, "docker", docker)
    assert containers.network("t", "capbench-egress-t") == "capbench-egress-t"
    subnets = [a[a.index("--subnet") + 1] for a in calls]
    assert len(subnets) == 2 and subnets[0] != subnets[1]
    assert all(s.startswith("10.213.") and s.endswith(".0/24") for s in subnets)


def test_other_network_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    def docker(*_args: str, **_kwargs: object) -> str:
        raise ValueError("Docker network failed: permission denied")

    monkeypatch.setattr(containers, "docker", docker)
    with pytest.raises(ValueError, match="permission denied"):
        containers.network("t", "capbench-egress-t")
