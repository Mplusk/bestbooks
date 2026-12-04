"""Synthetic corruption checks for the accepted canon lineage."""

from test_candidate_resolutions import prepared, request_body  # noqa: F401
from test_private_workspace import site  # noqa: F401
from bookfactory.branches import CanonCommit, main_branch


def test_self_parented_canon_is_not_a_valid_scene_snapshot(prepared):
    client, factory, path, project, _, *_ = prepared
    body = request_body(client, path)
    with factory.begin() as db:
        commit = db.get(CanonCommit, main_branch(db, project).canon_head_id)
        commit.parent_id = commit.id
    assert client.get(path).status_code == 409
    assert client.post(path, json=body).status_code == 409
