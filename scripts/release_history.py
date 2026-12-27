"""Shared private release journal. Only current.json can be replaced."""
import base64
from copy import deepcopy
import hashlib
import json
from botocore.exceptions import ClientError


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def restored_signature(state):
    """Ignore only regenerated metadata after a confirmed CF rollback."""
    state = deepcopy(state)
    stacks = state["stacks"].values() if "stacks" in state else [state]
    for stack in stacks:
        stack.pop("updated", None)
        stack.pop("status", None)
    if "latest" in state:
        state["latest"].pop("revision", None)
        if state["alias"]:
            state["alias"].pop("RevisionId", None)
    return digest(encode(state))


def matches(state, receipt):
    if receipt["after_signature"] == digest(encode(state)):
        return True
    stacks = state["stacks"].values() if "stacks" in state else [state]
    return (any(s.get("status") == "UPDATE_ROLLBACK_COMPLETE" for s in stacks)
            and restored_signature(state) == receipt["restored_signature"])


class History:
    """Adapters supply get/put, validate_id and require. One instance per job."""

    def private_diff(self, prefix, before, after):
        import difflib
        def lines(value):
            return json.dumps(value, sort_keys=True, indent=2).splitlines(keepends=True)
        diff = difflib.unified_diff(lines(before), lines(after), "deployed", "planned")
        self.put(prefix + "changes.diff", "".join(diff).encode())

    def immutable(self, key, data):
        try:
            return self.put(key, data)
        except ClientError as error:
            if error.response["Error"]["Code"] != "PreconditionFailed":
                raise
            self.require(self.get(key) == data, "conflicting_release_evidence")

    def current(self):
        response = self.s3.get_object(Bucket=self.settings["archive_bucket"], Key="current.json")
        self.require(response.get("VersionId") not in (None, "", "null")
                     and response["ServerSideEncryption"] == "AES256", "unprotected_pointer")
        pointer = json.loads(response["Body"].read(4096))
        identifier = self.validate_id(pointer["release"])
        raw = self.get(f"releases/{identifier}/receipt.json")
        receipt = json.loads(raw)
        self.require(receipt["release"] == identifier and receipt["result"] == "verified"
                     and pointer["sha256"] == digest(raw), "invalid_pointer")
        self.pointer_etag = response["ETag"]
        return receipt

    def baseline_receipt(self, state):
        receipt = self.current()
        self.require(matches(state, receipt), "unrecognized_baseline")
        return receipt

    def resume(self, bundle, version, observed, *, recovery=False):
        """Return current, repair or deploy. A recovery job can never deploy."""
        receipt = self.current()
        if receipt["release"] == bundle["release"]:
            self.require(matches(observed, receipt), "changed_completed_release")
            return "current", receipt
        self.require(self.pointer_etag == bundle["parent"] and matches(bundle["baseline"], receipt),
                     "changed_release_parent")
        if not recovery and observed == bundle["baseline"]:
            return "deploy", receipt
        # A changed baseline permits only evidence repair for a previously started plan.
        selected, recorded = self.recovery_candidate(bundle["release"])
        self.require(selected == version and recorded == bundle, "changed_recovery_plan")
        return "repair", receipt

    def preview_repair(self, identifier, observed):
        version, bundle = self.recovery_candidate(identifier)
        mode, _ = self.resume(bundle, version, observed, recovery=True)
        self.require(mode == "repair", "already_recorded")
        before = bundle["baseline"]
        fields = {"latest": "Lambda version or configuration", "alias": "alias",
                  "mapping": "queue trigger", "rule": "recovery schedule", "template": "stack",
                  "templates": "stacks", "service": "worker revision or count", "digest": "image",
                  "runtime_policies": "runtime permissions", "task": "task definition"}
        changes = [label for key, label in fields.items() if observed.get(key) != before.get(key)]
        return version, bundle, ", ".join(changes) or "release metadata only"

    def start(self, bundle, version):
        """Persist the approved candidate identity before the first runtime write."""
        self.immutable("releases/" + bundle["release"] + "/intent.json", encode({
            "candidate": version, "parent": self.pointer_etag, "bundle": digest(encode(bundle))}))

    def recovery_candidate(self, identifier):
        self.validate_id(identifier)
        intent = json.loads(self.get(f"releases/{identifier}/intent.json"))
        version = intent["candidate"]
        raw = self.get(f"candidates/{identifier}/bundle.json", version=version)
        bundle = json.loads(raw)
        self.require(digest(encode(bundle)) == intent["bundle"] and bundle["parent"] == intent["parent"]
                     and bundle["release"] == identifier, "changed_candidate")
        return version, bundle

    def finish(self, receipt, state, *, seed=False):
        identifier = self.validate_id(receipt["release"])
        if seed:
            self.require(identifier == self.settings["seed_release"], "wrong_seed")
        data = encode(dict(receipt, after_signature=digest(encode(state)), restored_signature=restored_signature(state)))
        self.immutable(f"releases/{identifier}/receipt.json", data)
        pointer = encode({"release": identifier, "sha256": digest(data)})
        condition = {"IfNoneMatch": "*"} if seed else {"IfMatch": self.pointer_etag}
        response = self.s3.put_object(Bucket=self.settings["archive_bucket"], Key="current.json",
            Body=pointer, ServerSideEncryption="AES256",
            ChecksumSHA256=base64.b64encode(hashlib.sha256(pointer).digest()).decode(), **condition)
        self.require(response.get("VersionId") not in (None, "", "null"), "unversioned_pointer")
