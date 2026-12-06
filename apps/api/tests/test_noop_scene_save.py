"""Unchanged PUTs preserve evidence only when provenance and document match."""

import copy
import os
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import literature
from test_private_workspace import P, login, site  # noqa: F401


def make_scene(client, mailbox):
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={
        "title": "Дом", "text": "Утро."}).json()
    return project, scene, P + f"/projects/{project}/scenes/{scene['id']}"


def test_exact_save_reuses_human_revision_and_preserves_history(site):
    client, mailbox, factory = site
    project, scene, url = make_scene(client, mailbox)
    expected = scene["revision_id"]
    with factory.begin() as db:
        db.add(literature.Validation(id="check", project_id=project, scene_id=scene["id"],
                                     revision_id=expected, status="PASS", issues=[], coverage={}))
    response = client.put(url, json={"text": "Утро.", "title": "Дом", "expected_revision_id": expected})
    assert response.status_code == 200 and response.json()["revision_id"] == expected
    assert len(client.get(url + "/revisions").json()) == 1
    with factory() as db:
        assert db.get(literature.Validation, "check").revision_id == expected
    changed = client.put(url, json={"text": "Вечер.", "expected_revision_id": expected}).json()
    assert changed["revision_id"] != expected
    stale = client.put(url, json={"text": "Утро.", "expected_revision_id": expected})
    assert stale.status_code == 409
    assert len(client.get(url + "/revisions").json()) == 2


def test_document_format_and_title_are_not_discarded(site):
    client, mailbox, _ = site
    _, scene, url = make_scene(client, mailbox)
    doc = scene["document"]
    initial = client.put(url, json={"text": "Утро.", "document": doc,
                                   "expected_revision_id": scene["revision_id"]}).json()
    assert initial["revision_id"] != scene["revision_id"]
    saved = client.put(url, json={"text": "Утро.", "document": doc,
                                 "expected_revision_id": initial["revision_id"]}).json()
    assert saved["revision_id"] == initial["revision_id"]
    bold = copy.deepcopy(doc)
    bold["content"][0]["content"][0]["marks"] = [{"type": "bold"}]
    formatted = client.put(url, json={"text": "Утро.", "document": bold,
                                      "expected_revision_id": saved["revision_id"]}).json()
    assert formatted["revision_id"] != saved["revision_id"]
    renamed = client.put(url, json={"text": "Утро.", "document": bold, "title": "Утро",
                                    "expected_revision_id": formatted["revision_id"]}).json()
    assert renamed["revision_id"] != formatted["revision_id"] and renamed["title"] == "Утро"


def test_provenance_transition_and_restore_still_create_revisions(site):
    client, mailbox, factory = site
    _, scene, url = make_scene(client, mailbox)
    with factory.begin() as db:
        rev = db.get(literature.Revision, scene["revision_id"])
        rev.source, rev.provider = "ai", "fixture"
    author = client.put(url, json={"text": "Утро.", "expected_revision_id": scene["revision_id"]}).json()
    assert author["revision_id"] != scene["revision_id"]
    history = client.get(url + "/revisions").json()
    saved = next(row for row in history if row["id"] == author["revision_id"])
    assert saved["source"] == "human" and saved["provider"] == "fixture"
    same = client.put(url, json={"text": "Утро.", "expected_revision_id": author["revision_id"]}).json()
    assert same["revision_id"] == author["revision_id"]
    restored = client.post(url + "/restore", json={"revision_id": author["revision_id"],
                           "expected_revision_id": author["revision_id"]}).json()
    assert restored["revision_id"] != author["revision_id"]
    history = client.get(url + "/revisions").json()
    assert next(row for row in history if row["id"] == restored["revision_id"])["source"] == "restore"


def test_stale_branch_head_refuses_noop(site):
    from bookfactory.branches import BranchHead, main_branch
    client, mailbox, factory = site
    project, scene, url = make_scene(client, mailbox)
    with factory.begin() as db:
        head = db.get(BranchHead, (main_branch(db, project).id, scene["id"]))
        head.draft_revision_id = None
    result = client.put(url, json={"text": "Утро.", "expected_revision_id": scene["revision_id"]})
    assert result.status_code == 409
    assert len(client.get(url + "/revisions").json()) == 1


def test_branch_route_remains_an_explicit_edit(site):
    from bookfactory.branches import main_branch
    client, mailbox, factory = site
    project, scene, _ = make_scene(client, mailbox)
    with factory() as db:
        branch_id = main_branch(db, project).id
    response = client.put(P + f"/projects/{project}/branches/{branch_id}/scenes/{scene['id']}",
                          json={"text": "Утро.", "expected_revision_id": scene["revision_id"]})
    assert response.status_code == 200 and response.json()["revision_id"] != scene["revision_id"]


def test_corrupt_hash_refuses_to_replace_history(site):
    client, mailbox, factory = site
    _, scene, url = make_scene(client, mailbox)
    with factory.begin() as db:
        db.get(literature.Revision, scene["revision_id"]).sha256 = "a" * 64
    response = client.put(url, json={"text": "Утро.", "expected_revision_id": scene["revision_id"]})
    assert response.status_code == 409 and "сумма" in response.json()["detail"]
    assert len(client.get(url + "/revisions").json()) == 1


def test_corrupt_stored_document_is_not_silently_normalized(site):
    client, mailbox, factory = site
    _, scene, url = make_scene(client, mailbox)
    corrupted = copy.deepcopy(scene["document"])
    corrupted["unexpected"] = "tampered"
    with factory.begin() as db:
        db.get(literature.Revision, scene["revision_id"]).document = corrupted
    response = client.put(url, json={"text": "Утро.", "document": corrupted,
                                    "expected_revision_id": scene["revision_id"]})
    assert response.status_code == 409
    assert len(client.get(url + "/revisions").json()) == 1


@pytest.mark.parametrize("source", ["import", "human"])
def test_source_file_provenance_never_becomes_noop(site, source):
    from bookfactory.files import FileObject
    client, mailbox, factory = site
    project, scene, url = make_scene(client, mailbox)
    with factory.begin() as db:
        db.add(FileObject(id="file", project_id=project, sha256="a" * 64, size=1,
                          name="source.txt", media_type="text/plain", kind="import_source"))
        db.flush()
        revision = db.get(literature.Revision, scene["revision_id"])
        revision.source, revision.source_file_id = source, "file"
    response = client.put(url, json={"text": "Утро.", "expected_revision_id": scene["revision_id"]})
    assert response.status_code == 200 and response.json()["revision_id"] != scene["revision_id"]
    with factory() as db:
        original = db.get(literature.Revision, scene["revision_id"])
        assert original.source == source and original.source_file_id == "file"


def test_other_scene_revision_cannot_be_used_as_expected(site):
    client, mailbox, _ = site
    project, scene, url = make_scene(client, mailbox)
    other = client.post(P + f"/projects/{project}/books/{scene['book_id']}/scenes", json={
        "title": "Другая", "text": "Утро."}).json()
    response = client.put(url, json={"text": "Утро.", "expected_revision_id": other["revision_id"]})
    assert response.status_code == 409
    assert len(client.get(url + "/revisions").json()) == 1


def test_accepted_revision_remains_accepted_on_identical_save(site):
    from bookfactory.branches import BranchHead, main_branch
    client, mailbox, factory = site
    project, scene, url = make_scene(client, mailbox)
    with factory.begin() as db:
        db.get(literature.Scene, scene["id"]).accepted_revision_id = scene["revision_id"]
        db.get(BranchHead, (main_branch(db, project).id, scene["id"])).accepted_revision_id = scene["revision_id"]
    response = client.put(url, json={"text": "Утро.", "expected_revision_id": scene["revision_id"]})
    assert response.status_code == 200
    assert response.json()["status"] == "accepted" and response.json()["revision_id"] == scene["revision_id"]
    assert len(client.get(url + "/revisions").json()) == 1
