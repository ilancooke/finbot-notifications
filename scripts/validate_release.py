"""Verify and natively execute the exact ZIP in hosted CI, without application/AWS access."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from scripts.build_lambda import canonical, sha256, record
from scripts.release_core import verify_artifact, require


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--existing-deployment", action="store_true", help="Verify an original deployed ZIP without rebuilding it (installer only)")
    args = parser.parse_args()
    directory = args.directory.resolve()
    manifest_path = directory / "asset-manifest.json"
    if args.existing_deployment:
        from scripts.release_core import zip_entries
        zip_entries((directory / "lambda.zip").read_bytes())
        root = Path(__file__).resolve().parents[1]
        require(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip() == args.commit, "wrong_checkout")
        with tempfile.TemporaryDirectory() as temporary:
            extracted = Path(temporary) / "asset"
            with zipfile.ZipFile(directory / "lambda.zip") as archive:
                archive.extractall(extracted)
            dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True))
            manifest = record(extracted, directory / "lambda.zip", commit=args.commit,
                run_id=args.run_id, run_attempt=args.run_attempt, source_dirty=dirty)
            manifest["artifact_origin"] = "verified-deployed-seed"
    else:
        manifest = json.loads(manifest_path.read_text())
    verify_artifact((directory / "lambda.zip").read_bytes(), manifest, commit=args.commit,
                    run_id=args.run_id, run_attempt=args.run_attempt, native=False)
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as temporary:
        asset = Path(temporary) / "asset"
        with zipfile.ZipFile(directory / "lambda.zip") as archive:
            archive.extractall(asset)  # All paths/limits/symlinks validated above.
        subprocess.run([sys.executable, "-I", "-S", str(root / "scripts/verify_lambda.py"), str(asset),
                        str(root / "examples/earnings.extracted.json"), "--native"], check=True, timeout=60)
    manifest["native_verified"] = True
    manifest["verifier_sha256"] = sha256((root / "scripts/verify_lambda.py").read_bytes())
    manifest_path.write_bytes(canonical(manifest) + b"\n")


if __name__ == "__main__":
    main()
