"""Do not lose author decisions before provenance-aware archive/canon exists."""

from test_extraction_decisions import fixture, preflight  # noqa: F401
import pytest
from fastapi import HTTPException

from bookfactory.transfers import export_project_drafts


def test_decision_allows_archive_but_blocks_unverified_scene_acceptance(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), 'kind': 'resolve_entity', 'reason': 'Из текста',
            'target': 'subject', 'entity_id': actor}
    assert client.post(path, json=body).status_code == 201
    base = f'/api/v1/projects/{project}'
    archive = client.get(base + '/archive-export')
    assert archive.status_code == 200, archive.text
    result = client.post(base + f"/scenes/{scene['id']}/accept", json={
        'expected_revision_id': scene['revision_id'], 'check_id': 'not-a-check',
    })
    assert result.status_code == 409 and 'решениями' in result.json()['detail']


def test_draft_transfer_refuses_to_drop_decisions(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), 'kind': 'resolve_entity', 'reason': 'Из текста',
            'target': 'subject', 'entity_id': actor}
    assert client.post(path, json=body).status_code == 201
    with factory() as db, pytest.raises(HTTPException) as error:
        export_project_drafts(project, db)
    assert error.value.status_code == 409
    assert 'авторские решения' in error.value.detail
