"""A retry can reuse a successful check job, never a stale/unverified/expired build."""
from copy import deepcopy
import pytest
from scripts.select_artifact import select
from scripts.release_core import Blocked

COMMIT = 'a' * 40


def payloads():
    return {
        'git/ref/heads/main': {'object': {'sha': COMMIT}},
        'actions/runs/100': dict(head_sha=COMMIT, head_branch='main', event='push', path='.github/workflows/ci.yml',
                                 status='completed', conclusion='failure', run_attempt=2),
        'actions/runs/100/attempts/2/jobs?per_page=100': {'total_count': 2, 'jobs': [dict(name='check', conclusion='success'), dict(name='delivery / apply', conclusion='failure')]},
        'actions/runs/100/artifacts?per_page=100': {'total_count': 1, 'artifacts': [dict(name='notifications-application-100-2', expired=False)]},
    }


def test_same_run_delivery_does_not_need_workflow_to_have_finished():
    assert select(COMMIT, '100', '2', '', 'push', lambda _: pytest.fail('same-run check already passed'),
                  validated_artifact='notifications-application-100-1') == ('100', '1')


def test_retry_uses_current_tools_and_passed_check_even_if_delivery_failed():
    data = payloads()
    assert select(COMMIT, '200', '1', '100', 'workflow_dispatch', data.__getitem__) == ('100', '2')


@pytest.mark.parametrize('field,value', [('head_sha', 'b' * 40), ('head_branch', 'feature'), ('event', 'pull_request'),
    ('path', '.github/workflows/other.yml'), ('status', 'in_progress')])
def test_retry_rejects_untrusted_or_incomplete_build(field, value):
    data = payloads()
    data['actions/runs/100'][field] = value
    with pytest.raises(Blocked, match='ineligible_ci_run'):
        select(COMMIT, '200', '1', '100', 'workflow_dispatch', data.__getitem__)


def test_retry_rejects_expired_artifact_with_actionable_rebuild_reason():
    data = payloads()
    data['actions/runs/100/artifacts?per_page=100']['artifacts'][0]['expired'] = True
    with pytest.raises(Blocked, match='ci_artifact_expired_or_missing_rebuild_current_main'):
        select(COMMIT, '200', '1', '100', 'workflow_dispatch', data.__getitem__)
    data = payloads()
    data['actions/runs/100/attempts/2/jobs?per_page=100']['jobs'][0]['conclusion'] = 'failure'
    with pytest.raises(Blocked, match='ci_check_not_successful'):
        select(COMMIT, '200', '1', '100', 'workflow_dispatch', data.__getitem__)


def test_retry_never_selects_stale_main_or_obsolete_attempt():
    data = payloads()
    data['git/ref/heads/main']['object']['sha'] = 'b' * 40
    with pytest.raises(Blocked, match='superseded_main'):
        select(COMMIT, '200', '1', '100', 'workflow_dispatch', data.__getitem__)
    data = payloads()
    data['actions/runs/100/artifacts?per_page=100']['artifacts'][0]['name'] = 'notifications-application-100-1'
    with pytest.raises(Blocked, match='ci_artifact_expired_or_missing'):
        select(COMMIT, '200', '1', '100', 'workflow_dispatch', data.__getitem__)


def test_delivery_retry_after_an_attempt_without_a_build():
    data = payloads()
    data["actions/runs/100"]["run_attempt"] = 3
    data["actions/runs/100/attempts/3/jobs?per_page=100"] = {"total_count": 1,
        "jobs": [{"name": "delivery / apply", "conclusion": "failure"}]}
    assert select(COMMIT, "200", "1", "100", "workflow_dispatch", data.__getitem__) == ("100", "2")
    data["actions/runs/100/attempts/3/jobs?per_page=100"]["jobs"][0]["name"] = "check"
    with pytest.raises(Blocked, match="ci_check_not_successful"):
        select(COMMIT, "200", "1", "100", "workflow_dispatch", data.__getitem__)
