"""Launch the complete CUDA Appearance workflow with a local browser."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import webbrowser

from . import local_postgres
from .check_cuda import SUCCESS_MESSAGE
from .run_demo import ROOT, check_port, port, private_password, wait_ready

PROJECT = "appearance-mini-cuda"


def check_preflight_exit(returncode, completed, *, windows):
    if completed and returncode == 0:
        return
    # The reported RTX 4090 probe decoded frames and ran the detector, then
    # Windows raised FAST_FAIL (0xC0000409) during native process teardown.
    # Only the disposable probe may continue on that exact exit status,
    # and only after its explicit successful completion message.
    if completed and windows and (returncode & 0xFFFFFFFF) == 0xC0000409:
        print("Warning: CUDA preflight completed, but native Windows shutdown reported 0xC0000409. "
              "Starting the application in a fresh process.", file=sys.stderr, flush=True)
        return
    raise RuntimeError(f"CUDA preflight did not complete successfully (exit status {returncode}). "
                       "See the output above.")


def run_preflight(config, env):
    command = [sys.executable, "-u", "-m", "tools.check_cuda", "--config", str(config)]
    completed = False
    with subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            if line.strip() == SUCCESS_MESSAGE:
                completed = True
        returncode = process.wait()
    check_preflight_exit(returncode, completed, windows=os.name == "nt")


def start(command, *, cwd, env):
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    return subprocess.Popen(command, cwd=cwd, env=env, **options)


def stop(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT)
        except OSError:
            process.terminate()
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        # This group belongs solely to the launcher.
        if os.name == "nt":
            subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"], check=False)
        else:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def docker_command(env):
    docker = shutil.which("docker")
    if docker is None:
        raise RuntimeError("A dedicated pgvector database is required. Set APPEARANCE_MINI_DSN or start a Docker CLI with a Linux container engine.")
    engine = subprocess.run([docker, "info", "--format", "{{.OSType}}"], cwd=ROOT, env=env,
                            capture_output=True, text=True)
    if engine.returncode or engine.stdout.strip() != "linux":
        raise RuntimeError("The built-in database needs a running Linux container engine. Use a dedicated PostgreSQL/pgvector database with APPEARANCE_MINI_DSN if the server cannot run Linux containers.")
    return [docker, "compose", "-p", PROJECT]


def database_mode(requested, env, data, postgres_port):
    if requested != "auto":
        return requested
    if env.get("APPEARANCE_MINI_DSN"):
        return "external"
    if postgres_port is not None or (data / local_postgres.SETTINGS_FILE).exists():
        return "local"
    if local_postgres.reachable(local_postgres.local_port(data, None)):
        return "local"
    if shutil.which("docker"):
        return "docker"
    return "local"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--api-port", type=port, default=8098)
    parser.add_argument("--web-port", type=port, default=3000)
    parser.add_argument("--db-port", type=port, default=55438, help="Port for the optional Docker database.")
    parser.add_argument("--database", choices=("auto", "local", "url", "docker"), default="auto",
                        help="Use local PostgreSQL, a privately entered connection URL, or Docker. Auto honors APPEARANCE_MINI_DSN.")
    parser.add_argument("--postgres-port", type=port, help="Existing local PostgreSQL port (default 5432).")
    parser.add_argument("--postgres-user", help="Explicitly allow administrator-assisted setup if the supplied login lacks privileges.")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if len({args.api_port, args.web_port, args.db_port}) != 3:
        parser.error("Choose distinct API, browser and database ports.")
    check_port(args.api_port)
    check_port(args.web_port)
    config = args.config.resolve()
    data = args.data_dir.resolve()
    env = {**os.environ, "NEXT_TELEMETRY_DISABLED": "1"}
    api = f"http://127.0.0.1:{args.api_port}"
    page = f"http://127.0.0.1:{args.web_port}/appearance-mini"
    env["APPEARANCE_MINI_API"] = api
    processes = []
    compose = None
    stop_db = False

    try:
        run_preflight(config, env)
        mode = database_mode(args.database, env, data, args.postgres_port)
        if mode == "local":
            env["APPEARANCE_MINI_DSN"] = local_postgres.bootstrap_local_postgres(
                data, args.postgres_port, args.postgres_user)
        elif mode in ("url", "external"):
            if mode == "url":
                # Keep supplied credentials out of command history and Git.
                connection = getpass("Paste the PostgreSQL connection URL: ").strip().strip('"')
                if not connection:
                    raise RuntimeError("A PostgreSQL connection URL is required.")
                env["APPEARANCE_MINI_DSN"] = connection
            env["APPEARANCE_MINI_DSN"] = local_postgres.prepare_supplied_dsn(
                env["APPEARANCE_MINI_DSN"], args.postgres_user)
        elif mode == "docker":
            compose = docker_command(env)
            password = private_password(data / "cuda-db-password")
            env["APPEARANCE_MINI_DB_PASSWORD"] = password
            env["APPEARANCE_MINI_DB_PORT"] = str(args.db_port)
            env["APPEARANCE_MINI_DSN"] = f"postgresql://postgres:{password}@127.0.0.1:{args.db_port}/appearance_mini"
            running = subprocess.run([*compose, "ps", "--status", "running", "--quiet", "db"],
                                     cwd=ROOT, env=env, check=True, capture_output=True, text=True)
            if not running.stdout.strip():
                check_port(args.db_port)
                stop_db = True
            subprocess.run([*compose, "up", "-d", "--wait", "db"], cwd=ROOT, env=env, check=True)

        npm = ["cmd.exe", "/d", "/c", "npm.cmd"] if os.name == "nt" else ["npm"]
        subprocess.run([*npm, "run", "build", "--prefix", "web"], cwd=ROOT, env=env, check=True)

        backend = start([sys.executable, "-m", "src.main", "--config", str(config), "--no-sources",
                         "--data-dir", str(data), "--port", str(args.api_port)], cwd=ROOT, env=env)
        processes.append(backend)
        wait_ready(api + "/capabilities", backend)
        frontend = start(["node", str(ROOT / "web/node_modules/next/dist/bin/next"), "start",
                          "--hostname", "127.0.0.1", "--port", str(args.web_port)], cwd=ROOT / "web", env=env)
        processes.append(frontend)
        wait_ready(page, frontend)
        print(f"Appearance Mini CUDA workflow ready at {page}", flush=True)
        print("Import an MP4, wait for detection, tracking and embeddings, then search. Press Ctrl+C here to stop.", flush=True)
        if not args.no_browser:
            webbrowser.open(page)
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
        raise RuntimeError("An Appearance Mini service stopped.")
    except KeyboardInterrupt:
        print("\nStopping Appearance Mini.", flush=True)
    finally:
        for process in reversed(processes):
            stop(process)
        if stop_db:
            subprocess.run([*compose, "stop", "db"], cwd=ROOT, env=env, check=False)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Could not start the CUDA workflow: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
