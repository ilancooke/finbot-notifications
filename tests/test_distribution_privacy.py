"""Build with a private canary present, and inspect the actual publishable archives."""
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import uuid
import zipfile


def test_private_deployment_values_are_excluded_from_distributions(tmp_path):
    root = Path(__file__).parents[1]
    project = tmp_path / "project"
    project.mkdir()
    for name in ("pyproject.toml", "MANIFEST.in", "README.md", "AGENTS.md", "Dockerfile", ".dockerignore",
                 "cdk.json", "package.json", "package-lock.json", "requirements-dev.lock", "requirements-runtime.lock"):
        shutil.copy2(root / name, project / name)
    for name in ("src", "infra", "docs", "examples", "scripts"):
        shutil.copytree(root / name, project / name, ignore=shutil.ignore_patterns(
            "config.prod.json", "*.local.json", "__pycache__", "*.egg-info"))
    canary = (uuid.uuid4().hex + "@example.test").encode()
    for name in ("config.prod.json", "config.local.json"):
        (project / "infra/cdk" / name).write_bytes(b'{"recipient":"' + canary + b'"}')
    result = subprocess.run([sys.executable, "-m", "build", "--no-isolation", "--outdir", str(tmp_path / "dist")],
        cwd=project, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    archive = next((tmp_path / "dist").glob("*.tar.gz"))
    with tarfile.open(archive) as package:
        names = package.getnames()
        assert any(n.endswith("/infra/cdk/config.example.json") for n in names)
        assert not any(n.endswith(("/config.prod.json", ".local.json")) for n in names)
        for member in package.getmembers():
            if member.isfile():
                assert canary not in package.extractfile(member).read(), member.name
    wheel = next((tmp_path / "dist").glob("*.whl"))
    with zipfile.ZipFile(wheel) as package:
        for name in package.namelist():
            assert not name.endswith(("/config.prod.json", ".local.json"))
            assert canary not in package.read(name), name
