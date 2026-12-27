"""Exercise the journal against conditional-write and interrupted-update behavior."""
import io
import json

import pytest
from botocore.exceptions import ClientError

from scripts.release_history import History, digest, encode


class Bucket:
    def __init__(self):
        self.objects = {}
        self.reads = []

    def put_object(self, *, Key, Body, **args):
        if args.get("IfNoneMatch") == "*":
            ok = Key not in self.objects
        else:
            ok = Key in self.objects and args["IfMatch"] == digest(self.objects[Key])
        if not ok:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.objects[Key] = Body
        return {"VersionId": digest(Body)}

    def get_object(self, *, Key, **args):
        self.reads.append(Key)
        data = self.objects[Key]
        return dict(VersionId=digest(data), ServerSideEncryption="AES256",
                    ETag=digest(data), Body=io.BytesIO(data))


class Journal(History):
    settings = {"archive_bucket": "fixture", "seed_release": "seed"}
    validate_id = staticmethod(str)

    def __init__(self, bucket):
        self.s3 = bucket

    @staticmethod
    def require(ok, message):
        if not ok:
            raise ValueError(message)

    def get(self, key, version=None):
        return self.s3.get_object(Key=key)["Body"].read()

    def put(self, key, data):
        return self.s3.put_object(Key=key, Body=data, IfNoneMatch="*")["VersionId"]


@pytest.fixture
def seeded():
    journal = Journal(Bucket())
    state = dict(status="UPDATE_COMPLETE", updated="old", role="limited", stack_id="stack",
                 latest=dict(sha="tested", revision="v1", config={"name": "café"}),
                 alias=dict(FunctionVersion="6", RevisionId="a"), mapping=dict(State="Enabled"))
    journal.finish(dict(release="seed", result="verified"), state, seed=True)
    return journal, state


def test_bounded_lookup_and_stale_writer(seeded):
    journal, state = seeded
    stale = Journal(journal.s3)
    journal.s3.objects.update({f"releases/{i}/receipt.json": b"unused" for i in range(5000)})
    assert journal.baseline_receipt(state)["release"] == "seed"
    assert journal.s3.reads == ["current.json", "releases/seed/receipt.json"]
    stale.current()
    journal.finish(dict(release="new", result="verified"), state)
    with pytest.raises(ClientError):
        stale.finish(dict(release="late", result="verified"), state)
    assert journal.current()["release"] == "new"
    journal.s3.objects["releases/new/receipt.json"] += b" "
    with pytest.raises(ValueError, match="invalid_pointer"):
        journal.current()
    with pytest.raises(ValueError, match="conflicting"):
        journal.immutable("releases/new/receipt.json", b"altered")


def test_rollback_requires_verified_configuration_and_identity(seeded):
    journal, state = seeded
    state.update(updated="new", status="UPDATE_ROLLBACK_COMPLETE")
    state["alias"]["RevisionId"] = "b"
    state["latest"]["revision"] = "v2"
    assert journal.baseline_receipt(state)["release"] == "seed"
    for field, value in (("mapping", {"State": "Disabled"}), ("role", "other"),
                         ("status", "UPDATE_COMPLETE"), ("latest", {"sha": "other"}),
                         ("alias", {"FunctionVersion": "7"}), ("stack_id", "replacement")):
        with pytest.raises(ValueError, match="unrecognized"):
            journal.baseline_receipt({**state, field: value})


def test_interrupted_pointer_write_can_only_repair_started_exact_plan(seeded):
    journal, state = seeded
    journal.current()
    bundle = dict(release="next", parent=journal.pointer_etag, baseline=state)
    version = journal.put("candidates/next/bundle.json", encode(bundle))
    observed = dict(state, updated="new")
    with pytest.raises(KeyError):
        journal.resume(bundle, version, observed, recovery=True)
    journal.start(bundle, version)
    assert journal.resume(bundle, version, observed)[0] == "repair"
    assert journal.preview_repair("next", dict(observed, mapping={"State": "Disabled"})) == (
        version, bundle, "queue trigger")
    assert journal.resume(bundle, version, state, recovery=True)[0] == "repair"
    with pytest.raises(ValueError, match="changed_recovery_plan"):
        journal.resume(bundle, "wrong-version", observed)
    journal.finish(dict(release="next", result="verified"), observed)
    assert journal.resume(bundle, version, observed)[0] == "current"
    with pytest.raises(ValueError, match="changed_completed"):
        journal.resume(bundle, version, state)


def test_filings_rollback_preserves_stopped_state(seeded):
    journal, state = seeded
    journal.current()
    live = dict(stacks={"runtime": {"status": "UPDATE_COMPLETE", "updated": "old"},
                        "state": {"status": "UPDATE_COMPLETE", "updated": "old"}},
                service={"desiredCount": 0}, digest="original")
    journal.finish(dict(release="paused", result="verified"), live)
    live["stacks"]["runtime"].update(status="UPDATE_ROLLBACK_COMPLETE", updated="new")
    assert journal.baseline_receipt(live)["release"] == "paused"
    live["service"]["desiredCount"] = 1
    with pytest.raises(ValueError, match="unrecognized"):
        journal.baseline_receipt(live)
