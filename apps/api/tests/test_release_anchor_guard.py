"""A release must not silently discard anchored chronology or audit integrity."""

import copy
import os

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import book_audits, literature, releases


def make_audit(db, manifest, saved_hash=None):
    project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
    book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
    checksum = saved_hash or literature.manifest_hash(manifest)
    audit = book_audits.BookAudit(id=literature.uid(), project_id=project, book_id=book,
        status="PASS", binding={}, manifest=manifest, manifest_sha256=checksum,
        report={"problems": [], "manifest_sha256": checksum})
    db.add(audit)
    db.flush()
    return project, book, audit


def test_release_rejects_changed_saved_audit_even_if_current_hash_matches(isolated_engine, monkeypatch):
    current = {"scenes": [{"text": "Исходный текст"}], "previous_releases": []}
    altered = copy.deepcopy(current)
    altered["scenes"][0]["text"] = "Подменённый текст"
    with Session(isolated_engine) as db:
        project, book, audit = make_audit(db, altered, literature.manifest_hash(current))
        monkeypatch.setattr(book_audits, 'build_book_manifest', lambda *_: current)
        with pytest.raises(HTTPException) as error:
            releases.create_release(project, book, releases.ReleaseRequest(audit_id=audit.id), db)
        assert error.value.status_code == 409
        assert 'повреждён' in error.value.detail


@pytest.mark.parametrize("manifest", [
    {"scenes": [], "previous_releases": [], "assertion_time_anchors": [{"id": "a"}]},
    {"scenes": [], "previous_releases": [{"manifest": {"assertion_time_anchors": [{"id": "a"}]}}]},
    {"scenes": [], "previous_releases": [], "assertion_time_anchors": "invalid"},
])
def test_release_rejects_anchors_in_current_or_previous_book_and_malformed_scope(isolated_engine, manifest):
    with Session(isolated_engine) as db:
        project, book, audit = make_audit(db, manifest)
        with pytest.raises(HTTPException) as error:
            releases.create_release(project, book, releases.ReleaseRequest(audit_id=audit.id), db)
        assert error.value.status_code == 409
