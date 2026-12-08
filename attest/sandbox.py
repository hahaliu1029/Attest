"""One container per run, created from the product base image.

The image carries the product, its fixtures and the sandbox runtime (runtime/,
derived from Actus): a tool service on 8080 and Chromium's CDP on 9222. Both are
published on loopback with ephemeral host ports, so runs do not collide.
"""

from __future__ import annotations

import io
import tarfile
import time
from dataclasses import dataclass

import httpx

from attest.profile import HealthCheck, ProductProfile

COMMIT_LABEL = "attest.source.commit"
VNC_PORT = "5901/tcp"  # websockify in the runtime; used by the live view only


class SandboxError(RuntimeError):
    pass


@dataclass
class ExecResult:
    returncode: int | None
    output: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class SandboxClient:
    """HTTP client for the runtime's shell API. Every command gets a fresh shell session."""

    def __init__(self, base_url: str, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(base_url=base_url, trust_env=False)

    def _post(self, path: str, body: dict, timeout: float) -> dict:
        response = self._http.post(f"/api{path}", json=body, timeout=timeout)
        response.raise_for_status()
        envelope = response.json()
        if envelope.get("code") != 200:
            raise SandboxError(f"{path}: {envelope.get('msg')}")
        return envelope.get("data") or {}

    def exec(self, command: str, cwd: str | None = None, timeout: int = 120) -> ExecResult:
        data = self._post(
            "/shell/exec-command",
            {"command": command, "exec_dir": cwd, "wait_seconds": timeout},
            timeout=timeout + 30,
        )
        if data.get("status") != "running":
            return ExecResult(returncode=data.get("returncode"), output=data.get("output") or "")
        session_id = data["session_id"]
        output = self._post("/shell/read-shell-output", {"session_id": session_id}, timeout=30).get("output", "")
        self._post("/shell/kill-process", {"session_id": session_id}, timeout=30)
        return ExecResult(returncode=None, output=output, timed_out=True)

    def ready(self) -> bool:
        try:
            return self.exec("true", timeout=10).ok
        except (httpx.HTTPError, SandboxError):
            return False


class Sandbox:
    def __init__(self, container, client: SandboxClient, cdp_url: str, image_commit: str | None) -> None:
        self.container = container
        self.client = client
        self.cdp_url = cdp_url
        self.image_commit = image_commit
        self.vnc_port: int | None = None

    @classmethod
    def start(cls, profile: ProductProfile, run_id: str, boot_timeout: int = 180) -> "Sandbox":
        import docker  # imported here so unit tests need no Docker

        engine = docker.from_env()
        spec = profile.container
        name = f"attest-{run_id}"
        options = dict(
            detach=True,
            name=name,
            labels={"attest.run": run_id, "attest.product": profile.name},
            ports={port: ("127.0.0.1", None) for port in ("8080/tcp", "9222/tcp", VNC_PORT)},
            environment={"UVI_ARGS": "", **spec.environment, "CHROME_ARGS": spec.chrome_args},
            shm_size=spec.shm_size,
            mem_limit=spec.memory,
            privileged=spec.privileged,
        )
        try:
            container = engine.containers.create(spec.image, **options)
        except docker.errors.ImageNotFound:
            engine.images.pull(spec.image)
            container = engine.containers.create(spec.image, **options)

        try:
            container.start()
            container.reload()
            ports = container.attrs["NetworkSettings"]["Ports"]
            api_port = ports["8080/tcp"][0]["HostPort"]
            cdp_port = ports["9222/tcp"][0]["HostPort"]
            sandbox = cls(
                container,
                SandboxClient(f"http://127.0.0.1:{api_port}"),
                f"http://127.0.0.1:{cdp_port}",
                (container.image.labels or {}).get(COMMIT_LABEL),
            )
            vnc = ports.get(VNC_PORT) or []
            sandbox.vnc_port = int(vnc[0]["HostPort"]) if vnc else None
            deadline = time.monotonic() + boot_timeout
            while not sandbox.client.ready():
                if time.monotonic() > deadline:
                    raise SandboxError(f"sandbox runtime did not answer within {boot_timeout}s")
                time.sleep(2)
            return sandbox
        except (Exception, KeyboardInterrupt) as error:
            try:
                container.remove(force=True)
            except Exception as cleanup_error:
                error.add_note(f"Could not remove sandbox container {name}: {cleanup_error}")
            raise

    def put_file(self, directory: str, name: str, data: bytes) -> None:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
        if not self.container.put_archive(directory, buffer.getvalue()):
            raise SandboxError(f"could not copy {name} into {directory}")

    def wait_healthy(self, health: HealthCheck) -> None:
        deadline = time.monotonic() + health.timeout_seconds
        last = ExecResult(returncode=None, output="")
        while time.monotonic() < deadline:
            last = self.client.exec(health.command, timeout=60)
            if last.ok:
                return
            time.sleep(health.interval_seconds)
        raise SandboxError(
            f"product not healthy after {health.timeout_seconds}s; last health output:\n{last.output[-2000:]}"
        )

    def destroy(self) -> None:
        self.container.remove(force=True)
