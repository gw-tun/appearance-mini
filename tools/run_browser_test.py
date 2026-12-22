"""Run the real CUDA browser acceptance test with a recording on this computer."""
import argparse
from importlib.util import find_spec
import math
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def timestamp(value):
    """Accept seconds or a conventional minutes:seconds / hours:minutes:seconds timestamp."""
    parts = value.split(":")
    if len(parts) > 3 or not parts:
        raise ValueError("Enter seconds or minutes:seconds.")
    result = 0.0
    for index, part in enumerate(parts):
        number = float(part)
        if not math.isfinite(number) or number < 0 or (index and number >= 60):
            raise ValueError("Enter a valid timestamp.")
        result = result * 60 + number
    if result <= 0:
        raise ValueError("Choose a moment after the start of the video.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:3000")
    parser.add_argument("--video")
    parser.add_argument("--class", dest="label")
    parser.add_argument("--at", help="Seconds or minutes:seconds from the start of the video.")
    parser.add_argument("--description")
    args = parser.parse_args()
    if find_spec("playwright") is None:
        parser.error("Install the browser-test dependencies first using setup-windows.cmd.")
    try:
        with urlopen(args.url.rstrip("/") + "/api/appearance-mini/capabilities", timeout=5) as response:
            capabilities = json.load(response)
    except (OSError, URLError, ValueError):
        parser.error("Start the CUDA application with run-windows.cmd first and check its browser port.")
    if capabilities.get("demo"):
        parser.error("The browser test needs the CUDA application. Close demo mode and run run-windows.cmd.")
    video = Path((args.video or input("MP4 path on this server: ")).strip().strip('"')).expanduser().resolve()
    if not video.is_file() or video.suffix.lower() != ".mp4":
        parser.error("Choose an existing MP4 file on this computer.")
    label = (args.label or input("Object class (person, car, truck, bus, motorcycle, bicycle): ")).strip().lower()
    description = (args.description or input("Appearance description, for example a red car: ")).strip()
    if not label or not description:
        parser.error("Enter the object class and a text description.")
    try:
        seconds = timestamp(args.at or input("Approximate position in the MP4, for example 00:15: ").strip())
    except ValueError as exc:
        parser.error(str(exc))
    env = {
        **os.environ,
        "APPEARANCE_MINI_E2E_URL": args.url.rstrip("/"),
        "APPEARANCE_MINI_E2E_MP4": str(video),
        "APPEARANCE_MINI_E2E_DESCRIPTION": description,
        "APPEARANCE_MINI_E2E_CLASS": label,
        "APPEARANCE_MINI_E2E_AT": str(seconds),
    }
    result = subprocess.run([sys.executable, "-m", "pytest", "-s", "-q", "tests/e2e/test_appearance_mini.py"],
                            cwd=ROOT, env=env)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
