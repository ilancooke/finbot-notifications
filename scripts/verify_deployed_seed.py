"""Hosted installer-only verification of original Lambda bytes. No worker invocation."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import io
import traceback
from contextlib import redirect_stdout, redirect_stderr
from urllib.request import urlopen

import boto3

from scripts.build_lambda import sha256
from scripts.release_core import require


def main():
    settings = json.loads(os.environ["NOTIFICATIONS_DELIVERY_BINDINGS"])
    require(os.environ["GITHUB_REF"] == "refs/heads/main", "untrusted_workflow")
    client = boto3.client("lambda", region_name=settings["region"])
    function = client.get_function(FunctionName=settings["stack"])
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with urlopen(function["Code"]["Location"], timeout=30) as response:
            content = response.read(50*1024*1024+1)
        require(len(content) <= 50*1024*1024 and base64.b64encode(bytes.fromhex(sha256(content))).decode()
                == function["Configuration"]["CodeSha256"], "wrong_live_zip")
        (root/"lambda.zip").write_bytes(content)
        subprocess.run([sys.executable,"-m","scripts.validate_release",str(root),"--existing-deployment",
            "--commit",os.environ["GITHUB_SHA"],"--run-id",os.environ["GITHUB_RUN_ID"],
            "--run-attempt",os.environ["GITHUB_RUN_ATTEMPT"]],check=True)
        require(client.get_function_configuration(FunctionName=settings["stack"])["CodeSha256"] ==
                function["Configuration"]["CodeSha256"], "live_zip_changed")
        s3 = boto3.client("s3",region_name=settings["region"])
        prefix = "candidates/seed-verification/"+os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"]+"/"
        for name in ("lambda.zip","asset-manifest.json"):
            data=(root/name).read_bytes()
            s3.put_object(Bucket=settings["archive_bucket"],Key=prefix+name,Body=data,
                IfNoneMatch="*",ServerSideEncryption="AES256")
    print("Original deployed ZIP verified natively and retained privately. Worker not invoked.")


if __name__ == "__main__":
    os.umask(0o077)
    capture = io.StringIO()
    try:
        with redirect_stdout(capture), redirect_stderr(capture):
            main()
    except Exception:
        traceback.print_exc(file=capture)
        diagnostic = Path(os.environ["RUNNER_TEMP"])/"seed-verification.local.txt"
        diagnostic.write_text(capture.getvalue())
        print("Original deployment verification failed. No worker invocation or runtime change occurred.")
        raise SystemExit(1)
    print("Original deployed ZIP verified natively and retained privately. Worker not invoked.")
