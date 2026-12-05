import base64
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import boto3
import httpx
import psycopg
import pytest
import respx
from botocore.exceptions import ClientError
from typer.testing import CliRunner

import kahiye.core.settings
from kahiye.cli import app

pytestmark = pytest.mark.e2e
REPO_ROOT = Path(__file__).resolve().parents[3]
AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
APP_ID = "11111111111111111"
ACCOUNT = f"/v1/Account/{AUTH_ID}"
TOKEN = re.compile(r"kh_test_[0-9a-f]{12}_[A-Za-z0-9_-]{43}")
BUCKETS = ("kahiye-dev-recordings", "kahiye-dev-exports", "kahiye-dev-audio-cache", "kahiye-dev-fallback")
FAKES = {
    "KAHIYE_VOICE_BASE_URL": "https://voice.example.test",
    "KAHIYE_TOKEN_KEY_1": base64.b64encode(bytes(range(32))).decode(),
    "KAHIYE_PHONE_HMAC_KEY": base64.b64encode(bytes(range(1, 33))).decode(),
    "KAHIYE_CSRF_KEY": base64.b64encode(bytes(range(2, 34))).decode(),
    "KAHIYE_DEV_KMS_KEY": base64.b64encode(bytes(range(3, 35))).decode(),
    "KAHIYE_PLIVO_AUTH_ID": AUTH_ID,
    "KAHIYE_PLIVO_AUTH_TOKEN": "plivo-test-token",
}
SEED = ["seed-dev", "--number", "+919000000001", "--fallback-e164", "+919000000002"]
runner = CliRunner()


@dataclass(frozen=True)
class DevStack:
    project: str
    pg_port: int
    minio_port: int
    console_port: int


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    ports = [sock.getsockname()[1] for sock in sockets]
    for sock in sockets:
        sock.close()
    return ports


def eventually(check: Callable[[], bool], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.2)
    return False


def compose_up() -> tuple[DevStack, list[str], dict[str, str]]:
    stderr = ""
    for _ in range(3):
        stack = DevStack(f"kahiye-e2e-{secrets.token_hex(4)}", *free_ports(3))
        env = os.environ | {
            "DEV_PG_PORT": str(stack.pg_port),
            "DEV_MINIO_PORT": str(stack.minio_port),
            "DEV_MINIO_CONSOLE_PORT": str(stack.console_port),
        }
        compose = ["docker", "compose", "-p", stack.project, "-f", str(REPO_ROOT / "compose.dev.yml")]
        up = subprocess.run([*compose, "up", "-d", "--wait"], env=env, capture_output=True, text=True)
        if up.returncode == 0:
            return stack, compose, env
        subprocess.run([*compose, "down", "-v"], env=env, capture_output=True)
        stderr = up.stderr
        if "address already in use" not in stderr:
            break
    pytest.fail(stderr)


@pytest.fixture(scope="module")
def dev_stack() -> Iterator[DevStack]:
    stack, compose, env = compose_up()
    try:
        yield stack
    finally:
        subprocess.run([*compose, "down", "-v"], env=env, capture_output=True)


@pytest.fixture
def e2e_env(dev_stack: DevStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    text = (REPO_ROOT / "server/.env.example").read_text()
    text = text.replace("55432", str(dev_stack.pg_port)).replace("127.0.0.1:9000", f"127.0.0.1:{dev_stack.minio_port}")
    for name, value in FAKES.items():
        text, count = re.subn(rf"^{name}=$", f"{name}={value}", text, flags=re.MULTILINE)
        assert count == 1, name
    env_file = tmp_path / ".env"
    env_file.write_text(text)
    monkeypatch.setattr(kahiye.core.settings, "ENV_FILE", env_file)
    pairs = (line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#"))
    return {name: value for name, value in pairs if value}


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, f"{args}: {result.output}"
    return result.stdout


def test_fresh_stack_bootstraps_migrates_and_seeds_idempotently(dev_stack, e2e_env):
    with respx.mock(base_url="https://api.plivo.com") as plivo:
        create = plivo.post(f"{ACCOUNT}/Application/").respond(201, json={"message": "created", "app_id": APP_ID})
        update = plivo.post(f"{ACCOUNT}/Application/{APP_ID}/").respond(202, json={"message": "changed"})
        link = plivo.post(f"{ACCOUNT}/Number/919000000001/").respond(202, json={"message": "changed"})
        invoke("bootstrap-db")
        invoke("migrate")
        invoke("platform-settings", "allowlist", "add", "voice.example.test", "--adr", "0001")
        assert len(TOKEN.findall(invoke(*SEED))) == 1

        assert "database kahiye: exists" in invoke("bootstrap-db")
        invoke("migrate")
        assert TOKEN.findall(invoke(*SEED)) == []
    assert (create.call_count, update.call_count, link.call_count) == (1, 1, 2)

    s3 = boto3.client(
        "s3",
        endpoint_url=f"http://127.0.0.1:{dev_stack.minio_port}",
        aws_access_key_id=e2e_env["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=e2e_env["AWS_SECRET_ACCESS_KEY"],
        region_name="us-east-1",
    )
    assert set(BUCKETS) <= {bucket["Name"] for bucket in s3.list_buckets()["Buckets"]}
    for bucket in BUCKETS:
        with pytest.raises(ClientError, match="NoSuchBucketPolicy"):
            s3.get_bucket_policy(Bucket=bucket)


def test_each_role_serves_and_stops_on_sigterm(dev_stack, e2e_env, tmp_path):
    invoke("bootstrap-db")
    invoke("migrate")
    api_port, engine_port = free_ports(2)
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    env |= {name: value for name, value in e2e_env.items() if name.startswith(("KAHIYE_", "AWS_"))}
    env |= {"KAHIYE_API_PORT": str(api_port), "KAHIYE_ENGINE_PORT": str(engine_port)}
    kahiye = str(Path(sys.executable).parent / "kahiye")
    superuser = f"postgresql://postgres:postgres@127.0.0.1:{dev_stack.pg_port}/kahiye"

    def start(role: str) -> tuple[subprocess.Popen, Path]:
        log = tmp_path / f"{role}.log"
        with log.open("w") as out:
            process = subprocess.Popen([kahiye, "serve", "--role", role], env=env, stdout=out, stderr=subprocess.STDOUT)
        return process, log

    def serves(port: int, path: str, body: dict[str, str]) -> bool:
        try:
            response = httpx.get(f"http://127.0.0.1:{port}{path}", timeout=1)
        except httpx.TransportError:
            return False
        return response.status_code == 200 and response.json() == body

    def workers() -> int:
        with psycopg.connect(superuser) as conn:
            [(count,)] = conn.execute("select count(*) from procrastinate_workers").fetchall()
        return count

    ready = {"status": "ok", "replica": "local", "state": "ready"}
    for role, port, checks in (
        ("api", api_port, [("/live", {"status": "ok"})]),
        ("engine", engine_port, [("/live", {"status": "ok", "replica": "local"}), ("/ready", ready)]),
    ):
        process, log = start(role)
        try:
            for path, body in checks:
                assert eventually(partial(serves, port, path, body), 15), log.read_text()
            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=10) in (0, -signal.SIGTERM), log.read_text()
            lines = log.read_text().splitlines()
            # onnxruntime warns from native code at import, before any severity setting applies, when a
            # VM's PCI paths are non-standard (GitHub's Azure runners); it is not ours to log as JSON.
            lines = [line for line in lines if "[W:onnxruntime:" not in line]
            plain = [line for line in lines if not line.startswith("{")]
            assert not plain, f"{role} wrote non-JSON log lines: {plain}"
            events = [json.loads(line)["event"] for line in lines]
            assert any('"GET /live HTTP/1.1" 200' in event for event in events), events
            assert role == "api" or "replica_ready" in events, events
        finally:
            process.kill()

    process, log = start("worker")
    try:
        assert eventually(lambda: workers() == 2, 30), log.read_text()
        time.sleep(0.5)  # procrastinate registers before it installs its SIGTERM handler
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=20) == 0, log.read_text()
        assert workers() == 0
    finally:
        process.kill()
