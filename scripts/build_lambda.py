"""Build build/lambda.zip for Linux x86_64 and Python 3.13, without Docker or AWS. The same inputs give the same file."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def zip_asset(directory, destination):
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(p for p in Path(directory).rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(path.relative_to(directory).as_posix(), date_time=(2020, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())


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
    zip_asset(output, args.output / "lambda.zip")


if __name__ == "__main__":
    main()
