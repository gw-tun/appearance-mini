"""Install Appearance Mini into a fresh Windows Python environment."""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-detector", action="store_true",
                        help="Export the default pretrained torchvision detector if none was copied.")
    parser.add_argument("--skip-browser-tests", action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or sys.version_info[:2] != (3, 12) or struct.calcsize("P") != 8:
        parser.error("Run setup using 64-bit Python 3.12 on Windows.")
    if not shutil.which("npm.cmd"):
        parser.error("Install Node.js with npm and reopen your terminal.")

    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.is_file():
        run(sys.executable, "-m", "venv", ".venv")
    # Check the existing venv too, so a copied or outdated environment fails early.
    run(str(python), "-c", "import sys,struct; assert sys.version_info[:2]==(3,12) and struct.calcsize('P')==8")
    run(str(python), "-m", "pip", "install", "-r", "requirements-cuda.txt")
    run(str(python), "-m", "pip", "check")
    run("cmd.exe", "/d", "/c", "npm.cmd", "ci", "--prefix", "web")

    if not args.skip_browser_tests:
        run(str(python), "-m", "pip", "install", "-r", "tools/requirements-e2e.txt")
        run(str(python), "-m", "playwright", "install", "chromium")

    artifact = ROOT / "models" / "detector.pt"
    if args.export_detector and not artifact.exists():
        run(str(python), "-c", "import torch; assert torch.cuda.is_available(), 'CUDA must be available to export the detector'")
        run(str(python), "-m", "tools.export_detector", "--source", "torchvision:fasterrcnn_mobilenet_v3_large_fpn")
    elif not artifact.exists():
        print("Copy the trusted detector.pt and detector.pt.labels.json to models, or rerun with --export-detector.")
    print("Windows setup complete. Run run-windows.cmd when the detector and database are available.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
