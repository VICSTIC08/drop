"""Start the API and the worker as real, separate operating-system processes.

Used by the tests and the experiment that kill those processes on purpose. A
process killed this way gets no chance to clean up, which is the point: the
database has to be left consistent anyway.
"""

import os
import socket
import subprocess
import sys
import time

import httpx


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _environment(database_url: str, redis_url: str, extra: dict[str, str]) -> dict[str, str]:
    env = {**os.environ, "DATABASE_URL": database_url, "REDIS_URL": redis_url}
    env.update({"SWEEP_INTERVAL_SECONDS": "0", "DROP_FAILPOINTS": ""})
    env.update(extra)
    return env


def start_api(database_url: str, redis_url: str, **extra: str) -> tuple[subprocess.Popen, str]:
    """Start the API with no built-in worker. Returns the process and its base URL."""
    port = free_port()
    env = _environment(database_url, redis_url, {"WORKER_INTERVAL_SECONDS": "0", **extra})
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "drop.main:app", "--port", str(port)]
        + ["--log-level", "warning"],
        env=env,
    )
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base_url}/healthz", timeout=1).status_code == 200:
                return process, base_url
        except httpx.HTTPError:
            pass
        if process.poll() is not None:
            break
        time.sleep(0.1)
    stop(process)
    raise RuntimeError("the API process did not start")


def start_worker(
    database_url: str, redis_url: str, quiet: bool = False, **extra: str
) -> subprocess.Popen:
    env = _environment(database_url, redis_url, {"WORKER_INTERVAL_SECONDS": "0.05", **extra})
    output = subprocess.DEVNULL if quiet else None
    return subprocess.Popen([sys.executable, "-m", "drop.worker"], env=env, stderr=output)


def wait_for_exit(process: subprocess.Popen, seconds: float = 10) -> int:
    """Wait for a process to die and return its exit code (-9 means it was killed)."""
    return process.wait(timeout=seconds)


def stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
