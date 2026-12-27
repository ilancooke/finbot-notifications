"""Select an exact current-main native-checked build for same-run delivery or retry."""
import os
import re
from scripts.release import github, REPOSITORY
from scripts.release_core import Blocked, require

package = REPOSITORY.split("finbot-")[-1]


def select(commit, current_run, current_attempt, requested, event, fetch=github, *, validated_artifact=""):
    require(re.fullmatch(r"[0-9a-f]{40}", commit) is not None, "invalid_commit")
    if event == "push":
        require(not requested, "unexpected_retry_input")
        match = re.fullmatch(rf"{package}-application-"+re.escape(str(current_run))+r"-([0-9]+)", validated_artifact)
        require(match is not None and 0 < int(match[1]) <= int(current_attempt), "missing_validated_image_output")
        # needs.check.outputs retains its original attempt on failed-job reruns.
        return str(current_run), match[1]
    require(event == "workflow_dispatch" and re.fullmatch(r"[0-9]+", requested or "") is not None, "invalid_retry_run")
    require(fetch("git/ref/heads/main")["object"]["sha"] == commit, "superseded_main")
    run = fetch("actions/runs/" + requested)
    require(run["head_sha"] == commit and run["head_branch"] == "main" and run["event"] == "push"
            and run["path"] == ".github/workflows/ci.yml" and run["status"] == "completed", "ineligible_ci_run")
    latest = int(run["run_attempt"])
    require(latest > 0, "invalid_ci_attempt")
    attempt = None
    # A delivery-only rerun has no new validation job. Find the latest actual
    # validation, but never fall back past a failed/skipped validation attempt.
    for number in range(latest, max(0, latest-20), -1):
        jobs = fetch(f"actions/runs/{requested}/attempts/{number}/jobs?per_page=100")
        require(jobs["total_count"] <= 100, "unexpected_ci_job_pagination")
        validations = [j for j in jobs["jobs"] if j["name"] == "check"]
        if validations:
            require(len(validations) == 1 and validations[0]["conclusion"] == "success", "ci_check_not_successful")
            attempt = str(number)
            break
    require(attempt is not None, "validation_attempt_missing_rebuild_current_main")
    artifacts = fetch(f"actions/runs/{requested}/artifacts?per_page=100")
    name = f"{package}-application-{requested}-{attempt}"
    require(artifacts["total_count"] <= 100 and any(a["name"] == name and not a["expired"] for a in artifacts["artifacts"]),
            "ci_artifact_expired_or_missing_rebuild_current_main")
    return requested, attempt


def main():
    try:
        require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY and os.environ.get("GITHUB_REF") == "refs/heads/main", "untrusted_workflow")
        run, attempt = select(os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"],
            os.environ.get("REQUESTED_CI_RUN", ""), os.environ["GITHUB_EVENT_NAME"],
            validated_artifact=os.environ.get("VALIDATED_ARTIFACT", ""))
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"run_id={run}\nrun_attempt={attempt}\n")
    except Blocked as error:
        print(str(error))
        return 1
    except Exception:
        print("Unable to verify CI build metadata; no deployment attempted.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
