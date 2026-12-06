"""Archive must not deadlock a chapter-finding worker on PostgreSQL."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from bookfactory import branches, campaigns, chapter_audits, literature
from bookfactory.chapter_finding_adjudication import FindingReview
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa: F401


def test_export_fails_promptly_when_finding_review_is_locked(postgres):
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    def override():
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as client:
        project = client.post('/api/v1/projects', json={'title': 'Тест'}).json()['id']
        book = client.post(f'/api/v1/projects/{project}/books', json={'title': 'Книга'}).json()['id']
        with postgres.begin() as db:
            chapter = campaigns.Chapter(id=literature.uid(), project_id=project, book_id=book, title='Глава', order=0)
            db.add(chapter)
            db.flush()
            audit = chapter_audits.ChapterAudit(id=literature.uid(), project_id=project, chapter_id=chapter.id,
                branch_id=branches.main_branch(db, project).id, status='FAIL', binding={}, manifest={},
                manifest_sha256='0'*64, fence=0, lease=0, due=0)
            db.add(audit)
            db.flush()
            finding = FindingReview(id=literature.uid(), project_id=project, audit_id=audit.id, side='primary',
                status='queued', snapshot={}, snapshot_sha256='1'*64, result=None, fence=0, lease=0, due=0,
                created_at=1)
            db.add(finding)
            finding_id = finding.id
        with postgres() as worker:
            worker.scalar(select(FindingReview).where(FindingReview.id == finding_id).with_for_update())
            result = client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
            assert result.status_code == 409 and 'История замечаний главы изменяется' in result.text
            # The export released its project lock, so the worker is free to
            # acquire it rather than forming Project -> FindingReview -> Project.
            worker.scalar(select(literature.Project).where(literature.Project.id == project).with_for_update(nowait=True))
        with postgres() as db:
            assert db.get(FindingReview, finding_id).status == 'queued'
