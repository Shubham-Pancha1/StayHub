"""StayHub One-Click Application Launcher.

Automatically verifies runtimes, installs missing dependencies, prevents
duplicate server processes, starts FastAPI backend + Vite frontend, opens
the browser, and shuts down spawned child process trees cleanly on exit.

Usage:
    python run.py           # Start StayHub and open browser
    python run.py --no-browser
    python run.py --check   # Verify runtimes, deps, and ports without starting
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_DIR = ROOT_DIR / "frontend"
ENV_FILE = BACKEND_DIR / ".env"
ENV_EXAMPLE = BACKEND_DIR / ".env.example"
REQUIREMENTS_FILE = BACKEND_DIR / "requirements.txt"

BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_HOST = "127.0.0.1"
FRONTEND_PORT = 5173
BACKEND_HEALTH_URL = f"http://{BACKEND_HOST}:{BACKEND_PORT}/api/health"
FRONTEND_URL = f"http://{FRONTEND_HOST}:{FRONTEND_PORT}"

REQUIRED_PY_MODULES = (
    "fastapi",
    "uvicorn",
    "sqlalchemy",
    "httpx",
    "dotenv",
    "pydantic",
)


def log(msg: str) -> None:
    print(f"[StayHub Launcher] {msg}", flush=True)


def is_port_in_use(host: str, port: int) -> bool:
    """Return True if a socket is listening or cannot be bound on (host, port)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        if probe.connect_ex((host, port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as binder:
        try:
            binder.bind((host, port))
            return False
        except OSError:
            return True


def http_ready(url: str, timeout: float = 1.5) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def find_npm_executable() -> str | None:
    if os.name == "nt":
        return shutil.which("npm.cmd") or shutil.which("npm")
    return shutil.which("npm")


def check_runtimes() -> tuple[bool, str | None]:
    if sys.version_info < (3, 10):
        log(f"ERROR: Python 3.10+ is required (found {sys.version.split()[0]}).")
        return False, None

    node_exe = shutil.which("node")
    npm_exe = find_npm_executable()
    if not node_exe or not npm_exe:
        log("ERROR: Node.js and npm are required. Install Node.js LTS from https://nodejs.org/")
        return False, None

    return True, npm_exe


def ensure_env_file() -> None:
    if ENV_FILE.exists():
        return
    if ENV_EXAMPLE.exists():
        shutil.copy2(ENV_EXAMPLE, ENV_FILE)
        log("Created backend/.env from backend/.env.example. Add your API keys before running live searches.")
    else:
        log("WARNING: backend/.env not found. Create it with SCRAPINGDOG_API_KEY, GOOGLE_MAPS_API_KEY, and GEMINI_API_KEY.")


def ensure_backend_dependencies() -> bool:
    missing = [mod for mod in REQUIRED_PY_MODULES if importlib.util.find_spec(mod) is None]
    if not missing:
        return True

    log(f"Missing Python packages ({', '.join(missing)}). Installing from backend/requirements.txt...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)],
        cwd=str(ROOT_DIR),
    )
    if result.returncode != 0:
        log("ERROR: Failed to install backend Python dependencies.")
        return False
    return True


def ensure_frontend_dependencies(npm_exe: str) -> bool:
    node_modules = FRONTEND_DIR / "node_modules"
    vite_bin = node_modules / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")
    if node_modules.exists() and vite_bin.exists():
        return True

    log("Installing frontend dependencies (npm install)...")
    result = subprocess.run([npm_exe, "install"], cwd=str(FRONTEND_DIR))
    if result.returncode != 0:
        log("ERROR: Failed to install frontend npm dependencies.")
        return False
    return True


def terminate_process_tree(proc: subprocess.Popen | None, name: str) -> None:
    if proc is None or proc.poll() is not None:
        return
    log(f"Stopping {name} (PID {proc.pid})...")
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def wait_for_url(url: str, proc: subprocess.Popen | None, name: str, timeout_s: float = 40.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            log(f"ERROR: {name} exited unexpectedly with code {proc.returncode}.")
            return False
        if http_ready(url):
            return True
        time.sleep(0.15)
    log(f"ERROR: Timed out waiting for {name} at {url}.")
    return False


def run_preflight_check() -> int:
    ok, npm_exe = check_runtimes()
    if not ok or not npm_exe:
        return 1
    ensure_env_file()
    if not ensure_backend_dependencies():
        return 1
    if not ensure_frontend_dependencies(npm_exe):
        return 1

    backend_up = http_ready(BACKEND_HEALTH_URL)
    frontend_up = http_ready(FRONTEND_URL)
    log(f"Runtime check OK (Python {sys.version.split()[0]}, npm: {npm_exe})")
    log(f"Backend port {BACKEND_PORT}: {'RUNNING' if backend_up else ('OCCUPIED' if is_port_in_use(BACKEND_HOST, BACKEND_PORT) else 'FREE')}")
    log(f"Frontend port {FRONTEND_PORT}: {'RUNNING' if frontend_up else ('OCCUPIED' if is_port_in_use(FRONTEND_HOST, FRONTEND_PORT) else 'FREE')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="StayHub one-click launcher")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--check", action="store_true", help="Run preflight checks only and exit")
    args = parser.parse_args()

    if args.check:
        return run_preflight_check()

    ok, npm_exe = check_runtimes()
    if not ok or not npm_exe:
        return 1

    ensure_env_file()
    if not ensure_backend_dependencies():
        return 1
    if not ensure_frontend_dependencies(npm_exe):
        return 1

    spawned_backend: subprocess.Popen | None = None
    spawned_frontend: subprocess.Popen | None = None

    def cleanup(*_args) -> None:
        terminate_process_tree(spawned_frontend, "StayHub Frontend")
        terminate_process_tree(spawned_backend, "StayHub Backend")

    signal.signal(signal.SIGINT, lambda *_: (cleanup(), sys.exit(0)))
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: (cleanup(), sys.exit(0)))

    try:
        # 1. Start or reuse Backend
        if http_ready(BACKEND_HEALTH_URL, timeout=2.0):
            log(f"StayHub Backend is already running at http://{BACKEND_HOST}:{BACKEND_PORT} (skipping duplicate launch).")
        elif is_port_in_use(BACKEND_HOST, BACKEND_PORT):
            log(f"ERROR: Port {BACKEND_PORT} is already in use by another process. Free port {BACKEND_PORT} and retry.")
            return 1
        else:
            log(f"Starting FastAPI backend at http://{BACKEND_HOST}:{BACKEND_PORT}...")
            spawned_backend = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--app-dir",
                    str(BACKEND_DIR),
                    "--host",
                    BACKEND_HOST,
                    "--port",
                    str(BACKEND_PORT),
                ],
                cwd=str(ROOT_DIR),
            )
            if not wait_for_url(BACKEND_HEALTH_URL, spawned_backend, "StayHub Backend", timeout_s=45.0):
                cleanup()
                return 1
            log("Backend healthy.")

        # 2. Start or reuse Frontend
        if http_ready(FRONTEND_URL, timeout=2.0):
            log(f"StayHub Frontend is already running at {FRONTEND_URL} (skipping duplicate launch).")
        elif is_port_in_use(FRONTEND_HOST, FRONTEND_PORT):
            log(f"ERROR: Port {FRONTEND_PORT} is already in use by another process. Free port {FRONTEND_PORT} and retry.")
            cleanup()
            return 1
        else:
            log(f"Starting Vite frontend at {FRONTEND_URL}...")
            spawned_frontend = subprocess.Popen(
                [
                    npm_exe,
                    "run",
                    "dev",
                    "--",
                    "--host",
                    FRONTEND_HOST,
                    "--port",
                    str(FRONTEND_PORT),
                    "--strictPort",
                ],
                cwd=str(FRONTEND_DIR),
            )
            if not wait_for_url(FRONTEND_URL, spawned_frontend, "StayHub Frontend", timeout_s=45.0):
                cleanup()
                return 1
            log("Frontend ready.")

        if not args.no_browser:
            log(f"Opening StayHub in browser: {FRONTEND_URL}")
            webbrowser.open(FRONTEND_URL)

        if spawned_backend is None and spawned_frontend is None:
            log("Both StayHub servers were already active. Nothing new spawned; exiting launcher cleanly.")
            return 0

        log("StayHub is running. Press Ctrl+C in this window to stop all started servers cleanly.")
        while True:
            if spawned_backend is not None and spawned_backend.poll() is not None:
                log(f"StayHub Backend stopped unexpectedly (exit code {spawned_backend.returncode}).")
                cleanup()
                return 1
            if spawned_frontend is not None and spawned_frontend.poll() is not None:
                log(f"StayHub Frontend stopped unexpectedly (exit code {spawned_frontend.returncode}).")
                cleanup()
                return 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        cleanup()
        return 0
    finally:
        cleanup()


if __name__ == "__main__":
    sys.exit(main())
