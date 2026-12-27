"""Build an attributable Linux/Python 3.13 ZIP once, without Docker or AWS."""
import argparse
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def sha256(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def file_entries(directory):
    result = []
    for path in sorted(Path(directory).rglob("*")):
        if path.is_symlink():
            raise ValueError("Asset symlinks are forbidden")
        if path.is_file():
            content = path.read_bytes()
            result.append(dict(path=path.relative_to(directory).as_posix(), sha256=sha256(content), size_bytes=len(content)))
    return sorted(result, key=lambda entry: entry["path"])


def zip_asset(directory, destination):
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for entry in file_entries(directory):
            info = zipfile.ZipInfo(entry["path"], date_time=(2020, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (Path(directory) / entry["path"]).read_bytes())


def record(directory, destination, *, commit, run_id, run_attempt, source_dirty):
    entries = file_entries(directory)
    return dict(schema_version=1, artifact_origin="ci-build", commit=commit, run_id=str(run_id), run_attempt=str(run_attempt),
        source_dirty=source_dirty, runtime="python3.13", architecture="x86_64", platform="manylinux2014_x86_64",
        compatibility="notification-dispatch-v1", zip_sha256=sha256(Path(destination).read_bytes()),
        tree_sha256=sha256(canonical(entries)),
        runtime_lock_sha256=sha256((ROOT / "requirements-runtime.lock").read_bytes()), files=entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "build")
    args = parser.parse_args()
    output = args.output / "lambda"
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
        "--no-compile", "--no-deps", "--only-binary=:all:", "--platform", "manylinux2014_x86_64", "--python-version", "3.13",
        "--implementation", "cp", "--abi", "cp313", "--target", str(output),
        "-r", str(ROOT / "requirements-runtime.lock")], check=True)
    shutil.copytree(ROOT / "src/finbot_notifications", output / "finbot_notifications",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    destination = args.output / "lambda.zip"
    zip_asset(output, destination)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True))
    manifest = record(output, destination, commit=commit, run_id=os.environ.get("GITHUB_RUN_ID", "local"),
        run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", "local"), source_dirty=dirty)
    (args.output / "asset-manifest.json").write_bytes(canonical(manifest) + b"\n")


if __name__ == "__main__":
    main()
