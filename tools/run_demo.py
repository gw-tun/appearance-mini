"""Launch the local demo database, API and browser application."""
import argparse
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "appearance-mini-demo"


def private_password(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        value = path.read_text().strip()
    else:
        value = secrets.token_hex(24)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(value + "\n")
    if not value:
        raise RuntimeError("The database password file is empty.")
    return value


def port(value):
    number = int(value)
    if not 1024 <= number <= 65535:
        raise argparse.ArgumentTypeError("Choose a port from 1024 to 65535.")
    return number


def check_port(number):
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", number))
    except OSError as exc:
        raise RuntimeError(f"Port {number} is already in use. Close the other service or choose a different port.") from exc


def wait_ready(url, process):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"A demo service exited with status {process.returncode}.")
        try:
            with urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(0.5)
    raise RuntimeError(f"The demo did not become ready at {url}.")


def terminate(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", type=port, default=8098)
    parser.add_argument("--web-port", type=port, default=3000)
    parser.add_argument("--db-port", type=port, default=55439)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if len({args.api_port, args.web_port, args.db_port}) != 3:
        parser.error("Choose distinct ports for the API, browser and database.")
    check_port(args.api_port)
    check_port(args.web_port)
    env = {**os.environ, "NEXT_TELEMETRY_DISABLED": "1"}
    data = ROOT / "data"
    api = f"http://127.0.0.1:{args.api_port}"
    page = f"http://127.0.0.1:{args.web_port}/appearance-mini"
    env["APPEARANCE_MINI_API"] = api
    compose = ["docker", "compose", "-p", PROJECT]
    processes = []
    stop_db = False
    try:
        subprocess.run(["npm", "run", "build", "--prefix", "web"], cwd=ROOT, env=env, check=True)
        if not env.get("APPEARANCE_MINI_DSN"):
            password = private_password(data / "demo-db-password")
            env["APPEARANCE_MINI_DB_PASSWORD"] = password
            env["APPEARANCE_MINI_DB_PORT"] = str(args.db_port)
            env["APPEARANCE_MINI_DSN"] = f"postgresql://postgres:{password}@127.0.0.1:{args.db_port}/appearance_mini"
            running = subprocess.run([*compose, "ps", "--status", "running", "--quiet", "db"],
                                     cwd=ROOT, env=env, check=True, capture_output=True, text=True)
            if not running.stdout.strip():
                check_port(args.db_port)
                stop_db = True
            subprocess.run([*compose, "up", "-d", "--wait", "db"], cwd=ROOT, env=env, check=True)

        backend = subprocess.Popen([sys.executable, "-m", "src.appearance_mini", "--demo",
                                    "--config", "config.yaml", "--data-dir", str(data),
                                    "--port", str(args.api_port)],
                                   cwd=ROOT, env=env, start_new_session=True)
        processes.append(backend)
        wait_ready(api + "/capabilities", backend)
        frontend = subprocess.Popen(["node_modules/.bin/next", "start", "--hostname", "127.0.0.1",
                                     "--port", str(args.web_port)],
                                    cwd=ROOT / "web", env=env, start_new_session=True)
        processes.append(frontend)
        wait_ready(page, frontend)
        print(f"Appearance Mini demo ready at {page}", flush=True)
        print("Click Load demo footage. Press Ctrl+C here to stop the demo.", flush=True)
        if not args.no_browser:
            webbrowser.open(page)
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
        raise RuntimeError("A demo service stopped.")
    except KeyboardInterrupt:
        print("\nStopping Appearance Mini demo.", flush=True)
    finally:
        for process in reversed(processes):
            terminate(process)
        if stop_db:
            subprocess.run([*compose, "stop", "db"], cwd=ROOT, env=env, check=False)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Could not start the demo: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
