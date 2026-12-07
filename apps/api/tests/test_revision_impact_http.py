"""Owner-scoped read-only revision comparison through the production router."""

from sqlalchemy import func, select

from bookfactory.literature import Book, Project, Revision, Scene, digest
from test_private_workspace import login, site  # noqa: F401


def test_revision_impact_owner_scope_and_fail_closed(site):
    client, mailbox, factory = site
    path = "/api/v1/projects/p/scenes/s/revision-impact"
    query = {"before_revision_id": "r1", "after_revision_id": "r2"}
    assert client.get(path, params=query).status_code == 401
    login(client, mailbox)
    with factory() as db:
        db.add_all([Project(id="p", title="P"), Project(id="other", title="Other")])
        db.flush()
        db.add_all([Book(id="b", project_id="p", title="B"), Book(id="ob", project_id="other", title="B")])
        db.flush()
        db.add_all([Scene(id="s", project_id="p", book_id="b", title="S"),
                    Scene(id="foreign", project_id="other", book_id="ob", title="F")])
        db.flush()
        db.add_all([Revision(id="r1", scene_id="s", text="ёж", sha256=digest("ёж")),
                    Revision(id="r2", scene_id="s", parent_id="r1", text="е\u0308ж", sha256=digest("е\u0308ж")),
                    Revision(id="r3", scene_id="s", parent_id="r2", text="текст", sha256=digest("текст")),
                    Revision(id="bad", scene_id="s", parent_id="r1", text="x", sha256="0" * 64),
                    Revision(id="secret", scene_id="foreign", text="секрет", sha256=digest("секрет"))])
        db.commit()
    response = client.get(path, params=query)
    assert response.status_code == 200
    result = response.json()
    assert result["normalized_text_identical"] is True
    assert result["text_identical"] is False
    assert result["semantic_impact"] == "not_checked" and result["can_reuse_checks"] is False
    advisory = result['advisory_dependency_plan']
    assert advisory['semantic_impact'] == 'unconfirmed' and advisory['evidence'] == 'none'
    assert advisory['executable'] is False and advisory['can_reuse_checks'] is False
    assert advisory['project_id'] == 'p' and advisory['scene_id'] == 's'
    assert advisory['before_revision_id'] == 'r1' and advisory['after_revision_id'] == 'r2'
    assert 'postedit_extractor' in advisory['stale_nodes'] and 'writer' not in advisory['stale_nodes']
    assert len(advisory['limitations']) == 3
    assert client.get(path, params=query).json() == result
    unchanged = client.get(path, params={'before_revision_id':'r1','after_revision_id':'r1'}).json()
    assert unchanged['text_identical'] and unchanged['advisory_dependency_plan'] is None
    assert "ёж" not in response.text
    assert client.get(path, params={**query, "after_revision_id": "secret"}).status_code == 404
    assert client.get("/api/v1/projects/other/scenes/s/revision-impact", params=query).status_code == 404
    assert client.get(path, params={**query, "after_revision_id": "missing"}).status_code == 404
    assert client.get(path, params={**query, "after_revision_id": "r3"}).status_code == 409
    assert client.get(path, params={**query, "after_revision_id": "bad"}).status_code == 409
    assert client.get(path, params={"before_revision_id": "", "after_revision_id": "r2"}).status_code == 422
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Revision)) == 5
        assert db.get(Scene, "s").revision_id is None
