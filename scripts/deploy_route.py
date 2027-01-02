"""Decide how a merge may deploy: none, code (by itself) or infrastructure (after approval in GitHub).

Only the worker's code file may differ for "code". Prints resource names, never values.
"""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def simplify(template):
    """Returns the template without its code file, and the code file's name."""
    text = json.dumps(template)
    for name, resource in template.get("Resources", {}).items():
        if resource["Type"] == "AWS::Lambda::Version":
            text = text.replace(name, "Version")  # every release publishes a new version under a new name
    template, code = json.loads(text), None
    for resource in template.get("Resources", {}).values():
        resource.pop("Metadata", None)  # build paths
        if resource["Type"] == "AWS::Lambda::Function":
            code = resource["Properties"].pop("Code")
    return template, code


def route(deployed, wanted):
    """Returns the route and what changed."""
    if deployed is None:
        return "infrastructure", ["the whole stack is new"]
    (old, old_code), (new, new_code) = simplify(deployed), simplify(wanted)
    if old != new:
        before, after = old.get("Resources", {}), new.get("Resources", {})
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        return "infrastructure", changed or ["stack settings"]
    return ("none", []) if old_code == new_code else ("code", ["worker code"])


def deployed_template(client, name):
    try:
        if client.describe_stacks(StackName=name)["Stacks"][0]["StackStatus"] == "REVIEW_IN_PROGRESS":
            return None
    except client.exceptions.ClientError as error:
        if "does not exist" in error.response["Error"]["Message"]:
            return None
        raise
    return client.get_template(StackName=name, TemplateStage="Original")["TemplateBody"]


def main(approved=None):
    """With an argument, fail if this merge now needs a different route than the one that was approved."""
    import boto3
    from infra.cdk.app import load_settings
    name = load_settings()[0].stack_name
    wanted = json.loads((ROOT / f"cdk.out/{name}.template.json").read_text("utf-8"))
    found, changed = route(deployed_template(boto3.client("cloudformation"), name), wanted)
    text = f"Route: **{found}**\n\n" + "".join(f"- {item}\n" for item in changed)
    print(text)
    for variable, line in (("GITHUB_OUTPUT", f"route={found}\n"), ("GITHUB_STEP_SUMMARY", text)):
        if os.environ.get(variable):
            with open(os.environ[variable], "a", encoding="utf-8") as out:
                out.write(line)
    if approved and found not in ("none", approved):
        raise SystemExit(f"this deployment was prepared as {approved} but is now {found}")


if __name__ == "__main__":
    main(*sys.argv[1:])
