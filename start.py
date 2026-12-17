"""Start the app from the project root: python start.py

http://127.0.0.1:8000/ is the login page. The API listens on port 8002.
The MCP server listens on port 8010.
"""

import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API_PORT = "8002"
MCP_PORT = "8010"
APP_CONTAINERS = ("skillproof-gateway", "skillproof-backend")
DEPENDENCIES = ("postgres", "redis", "neo4j", "mcp")


def _libpq_dir() -> Path | None:
    roots = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "PostgreSQL",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "PostgreSQL",
    ]
    found: list[Path] = []
    for root in roots:
        if root.is_dir():
            found.extend(root.glob("*/bin/libpq.dll"))
    if not found:
        return None

    def version_key(dll: Path) -> tuple[int, ...]:
        parts = [int(part) if part.isdigit() else 0 for part in dll.parent.parent.name.split(".")]
        return tuple(parts)

    return max(found, key=version_key).parent


def _load_env(path: Path, env: dict[str, str]) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in env:
            env[key] = value


def _compose(root: Path, *args: str) -> None:
    result = subprocess.run(["docker", "compose", *args], cwd=root)
    if result.returncode != 0:
        raise SystemExit("Docker dependencies did not start. Start Docker Desktop and run this again.")


def _stop_compose_app() -> None:
    subprocess.run(["docker", "update", "--restart=no", *APP_CONTAINERS], capture_output=True, text=True)
    subprocess.run(["docker", "stop", *APP_CONTAINERS], capture_output=True, text=True)


def _ensure_dependencies(root: Path) -> None:
    _stop_compose_app()
    _compose(root, "up", "-d", "--wait", "--wait-timeout", "180", *DEPENDENCIES)


def _host_services(env: dict[str, str]) -> None:
    env["MCP_URL"] = f"http://127.0.0.1:{MCP_PORT}/mcp"
    env["MCP_PROBE"] = "true"
    env["BACKEND_URL"] = f"http://127.0.0.1:{API_PORT}"
    env["REDIS_URL"] = "redis://127.0.0.1:6379/0"
    database = env.get("DATABASE_URL", "")
    database = database.replace("@postgres:", "@127.0.0.1:")
    database = database.replace("@localhost:5432/", "@127.0.0.1:5433/")
    database = database.replace("@127.0.0.1:5432/", "@127.0.0.1:5433/")
    if database:
        env["DATABASE_URL"] = database


def _wait_for_api(process: subprocess.Popen[bytes]) -> None:
    deadline = time.time() + 90
    url = f"http://127.0.0.1:{API_PORT}/healthz"
    while time.time() < deadline:
        if process.poll() is not None:
            raise SystemExit("API exited during startup.")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.5)
    raise SystemExit("API did not become ready.")


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> int:
    root = Path(__file__).resolve().parent
    backend = root / "Backend"
    gateway = root / "gateway"
    if not (backend / "app" / "main.py").is_file():
        raise SystemExit(f"Backend app not found at {backend}")
    if not (gateway / "main.py").is_file():
        raise SystemExit(f"Gateway app not found at {gateway}")
    env = os.environ.copy()
    _load_env(root / ".env", env)
    _ensure_dependencies(root)
    _host_services(env)
    env["FRONTEND_DIR"] = str(root / "Frontend")
    libpq = _libpq_dir()
    if libpq is not None:
        # The copy inside the virtualenv is blocked by Windows Application Control.
        env["PSYCOPG_IMPL"] = "python"
        env["PATH"] = str(libpq) + os.pathsep + env.get("PATH", "")
    api = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            API_PORT,
            "--reload",
            "--reload-dir",
            "app",
        ],
        cwd=backend,
        env=env,
    )
    try:
        _wait_for_api(api)
    except BaseException:
        _stop(api)
        raise
    try:
        return subprocess.call(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
                "--reload",
                "--reload-dir",
                ".",
            ],
            cwd=gateway,
            env=env,
        )
    finally:
        _stop(api)


if __name__ == "__main__":
    raise SystemExit(main())
