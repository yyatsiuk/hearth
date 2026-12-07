import json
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
    settings.write_text("one")
    (tmp_path / "compose.yaml").write_text("services: {searxng: {image: 'searxng/searxng:test'}}")
    digest = "searxng/searxng@sha256:" + "3" * 64
    monkeypatch.setattr(containers, "docker", lambda *args: f'["{digest}"]')
    pin = containers.search_pin(tmp_path)
    containers.verify_search_pin(tmp_path, pin)
    settings.write_text("two")
    with pytest.raises(ValueError, match="settings_sha256"):
        containers.verify_search_pin(tmp_path, pin)
    settings.write_text("one")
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


def test_lease_recovery_removes_interrupted_arm_first_and_keeps_other_batch(tmp_path, monkeypatch):
    owner = tmp_path / "owner"
    other = tmp_path / "other"
    owner.mkdir()
    other.mkdir()
    token = uuid4().hex
    container_lease.persist(owner, token, "test-daemon")
    label = f"label={container_lease.LABEL}={token}"
    arm, search, net = ("a" * 64, "b" * 64, "c" * 64)
    operations = []

    def fake_docker(*args):
        operations.append(args)
        if args[0] == "info":
            return "test-daemon"
        if args[0] == "ps":
            assert label in args
            return f"{arm} capbench-arm-{token}\n{search} capbench-searxng"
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
        assert json.loads((owner / "docker-lease.json").read_text())["token"] == fresh
        assert ("rm", "--force", "--volumes", arm) in operations
        assert operations.index(("rm", "--force", "--volumes", search)) < operations.index(
            ("network", "rm", net)
        )
        # Fresh invocation never created any resources.
        monkeypatch.setattr(
            container_lease, "docker", lambda *args: "test-daemon" if args[0] == "info" else ""
        )
    assert not (owner / "docker-lease.json").exists()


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
