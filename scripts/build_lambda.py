"""Build a Linux/Python 3.13 asset without Docker or cloud operations."""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    output = root / "build/lambda"
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
        "--no-compile", "--no-deps", "--only-binary=:all:", "--platform", "manylinux2014_x86_64", "--python-version", "3.13",
        "--implementation", "cp", "--abi", "cp313", "--target", str(output),
        "-r", str(root / "requirements-runtime.lock")], check=True)
    shutil.copytree(root / "src/finbot_notifications", output / "finbot_notifications",
        ignore=shutil.ignore_patterns("__pycache__"))
    entries = [{"path": p.relative_to(output).as_posix(), "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                "size_bytes": p.stat().st_size} for p in sorted(output.rglob("*")) if p.is_file()]
    manifest = dict(runtime="python3.13", platform="manylinux2014_x86_64",
        runtime_lock_sha256=hashlib.sha256((root / "requirements-runtime.lock").read_bytes()).hexdigest(), files=entries)
    (root / "build/asset-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
