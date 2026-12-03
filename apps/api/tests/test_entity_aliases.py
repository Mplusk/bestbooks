"""Author-approved aliases remain scoped, unambiguous and portable."""

import os
import io
import json
import hashlib
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature, semantic
from bookfactory.db import get_db


@pytest.fixture
def client(isolated_engine):
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    app.include_router(semantic.router, prefix="/api/v1")
    factory = sessionmaker(isolated_engine, expire_on_commit=False)

    def sessions():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = sessions
    with TestClient(app) as c:
        c.factory = factory
        yield c


def test_alias_api_conflict_snapshot_and_archive(client):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    base = f'/api/v1/projects/{p}'
    b = client.post(base + '/books', json={'title': 'Книга'}).json()['id']
    s = client.post(base + f'/books/{b}/scenes', json={
        'title': 'Сцена', 'text': 'Кот Тим заглянул в почтовый домик Тихой долины.'
    }).json()['id']
    place = client.post(base + '/entities', json={'name': 'Почтовый домик', 'kind': 'place'}).json()
    character = client.post(base + '/entities', json={'name': 'Тим', 'kind': 'character'}).json()
    client.post(base + '/entities', json={'name': 'Тайна', 'kind': 'secret'})
    with client.factory() as db:
        before = jobs.scene_context(db, p, s)
    response = client.put(base + f"/entities/{place['id']}/aliases", json={
        'aliases': ['почтовый домик Тихой долины']
    })
    assert response.status_code == 200 and response.json()['aliases'] == ['почтовый домик Тихой долины']
    with client.factory() as db:
        after = jobs.scene_context(db, p, s)
        assert before['world']['source_hash'] != after['world']['source_hash']
        assert 'Почтовый домик' in after['extractor_entity_hints']
    assert client.put(base + f"/entities/{character['id']}/aliases", json={
        'aliases': ['ПОЧТОВЫЙ ДОМИК ТИХОЙ ДОЛИНЫ']
    }).status_code == 409
    assert client.post(base + '/entities', json={'name': 'почтовый домик тихой долины', 'kind': 'item'}).status_code == 409
    archive = client.get(base + '/archive-export')
    restored = client.post('/api/v1/archives/import', files={'file': ('project.zip', archive.content, 'application/zip')})
    assert restored.status_code == 201, restored.text
    assert restored.json()['content_hash_verified'] is True
    entities = client.get(f"/api/v1/projects/{restored.json()['id']}/entities").json()
    restored_place = next(x for x in entities if x['name'] == 'Почтовый домик')
    assert restored_place['id'] != place['id']
    assert restored_place['aliases'] == ['почтовый домик Тихой долины']


def test_generic_envelope_does_not_resolve_without_explicit_alias(client):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    base = f'/api/v1/projects/{p}'
    first = client.post(base + '/entities', json={'name': 'Письмо без адреса', 'kind': 'item'}).json()
    second = client.post(base + '/entities', json={'name': 'Другое письмо', 'kind': 'item'}).json()
    with client.factory() as db:
        entities = db.query(semantic.Entity).filter_by(project_id=p).all()
        assert not semantic.entity_index(entities).get(semantic.entity_name_key('конверт'))
    assert first['id'] != second['id']


def test_alias_hint_never_reveals_canonical_name_absent_from_scene(client):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    base = f'/api/v1/projects/{p}'
    person = client.post(base + '/entities', json={'name': 'Королева Мира', 'kind': 'character'}).json()
    assert client.put(base + f"/entities/{person['id']}/aliases", json={'aliases': ['Незнакомка']}).status_code == 200
    with client.factory() as db:
        hints = jobs.extractor_entity_hints(db, p, 'Незнакомка прошла по площади.')
        assert hints == ['Незнакомка']
        entities = db.query(semantic.Entity).filter_by(project_id=p).all()
        assert list(semantic.entity_index(entities)['незнакомка']) == [person['id']]


def test_secret_alias_cannot_be_removed_or_reassigned_even_after_restore(client):
    from bookfactory.context_facts import visible_facts

    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    base = f'/api/v1/projects/{p}'
    b = client.post(base + '/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(base + f'/books/{b}/scenes', json={
        'title': 'Сцена', 'text': 'У двери стояла незнакомка.'
    }).json()['id']
    secret = client.post(base + '/entities', json={'name': 'Тайный владелец', 'kind': 'secret'}).json()
    alias_path = base + f"/entities/{secret['id']}/aliases"
    assert client.put(alias_path, json={'aliases': ['Незнакомка']}).status_code == 200
    with client.factory.begin() as db:
        db.add(literature.Fact(project_id=p, subject='Незнакомка', predicate='status',
            value='знает тайный пароль', status='accepted', source_type='author_declaration',
            modality='author_declaration'))
    assert client.put(alias_path, json={'aliases': []}).status_code == 409
    assert client.put(alias_path, json={'aliases': ['незнакомка']}).status_code == 409
    assert client.post(base + '/entities', json={'name': 'Незнакомка', 'kind': 'character'}).status_code == 409
    with client.factory() as db:
        assert visible_facts(db, p, scene) == []
    archive = client.get(base + '/archive-export')
    result = client.post('/api/v1/archives/import', files={'file': ('project.zip', archive.content, 'application/zip')})
    assert result.status_code == 201, result.text
    restored = result.json()['id']
    newbase = f'/api/v1/projects/{restored}'
    newsecret = next(e for e in client.get(newbase + '/entities').json() if e['kind'] == 'secret')
    assert client.put(newbase + f"/entities/{newsecret['id']}/aliases", json={'aliases': []}).status_code == 409
    restored_book = client.get(newbase + '/books').json()[0]['id']
    restored_scene = client.get(newbase + f'/books/{restored_book}/scenes').json()[0]['id']
    with client.factory() as db:
        assert visible_facts(db, restored, restored_scene) == []


def test_legacy_archive_without_alias_field_preserves_content_hash(client):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    client.post(f'/api/v1/projects/{p}/entities', json={'name': 'Тим', 'kind': 'character'})
    old = client.get(f'/api/v1/projects/{p}/archive-export').content
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(old)) as source, zipfile.ZipFile(output, 'w') as target:
        project = json.loads(source.read('project.json'))
        for entity in project['entities']:
            entity.pop('aliases', None)
        payload = json.dumps(project, ensure_ascii=False).encode()
        manifest = json.loads(source.read('manifest.json'))
        manifest['sha256'] = hashlib.sha256(payload).hexdigest()
        for name in source.namelist():
            data = (payload if name == 'project.json' else
                    json.dumps(manifest, ensure_ascii=False).encode() if name == 'manifest.json' else
                    source.read(name))
            target.writestr(name, data)
    result = client.post('/api/v1/archives/import', files={'file': ('old.zip', output.getvalue(), 'application/zip')})
    assert result.status_code == 201, result.text
    assert result.json()['content_hash_verified'] is True


def test_alias_declaration_matches_entity_not_literal_spelling(client, monkeypatch):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    base = f'/api/v1/projects/{p}'
    b = client.post(base + '/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(base + f'/books/{b}/scenes', json={
        'title': 'Сцена', 'text': 'Кот Тим спокоен.'
    }).json()
    e = client.post(base + '/entities', json={'name': 'Тим', 'kind': 'character'}).json()
    assert client.put(base + f"/entities/{e['id']}/aliases", json={'aliases': ['Кот Тим']}).status_code == 200
    source = {'scene_revision_id': scene['revision_id'], 'text': scene['text'],
              'plan': {'id': 'p'}, 'style': {'id': 's'},
              'world': {'frame': {'at': 1, 'layer': 'reality'}}}
    monkeypatch.setattr(jobs, 'scene_context', lambda *_: source)
    with client.factory.begin() as db:
        db.add(literature.Fact(project_id=p, subject='Тим', predicate='status', value='спокоен',
            source_type='author_declaration', modality='author_declaration', status='accepted'))
        db.flush()
        def verify(value):
            fact = {'subject': 'Кот Тим', 'predicate': 'status', 'value': value,
                    'quote': 'Кот Тим спокоен.', 'modality': 'narrated_observation',
                    'holder': None, 'basis_event_id': None}
            extracted = literature.save_ai_extractions(db, p, scene['id'], scene['revision_id'], [fact])
            common = {'status': 'succeeded', 'target_revision_id': scene['revision_id'],
                      'source_manifest_hash': literature.manifest_hash(source)}
            steps = [
                {**common, 'role': 'extractor', 'output': {'facts': [fact]}, 'extraction': extracted},
                {**common, 'role': 'continuity_reviewer', 'output': {'findings': [],
                    'plan_compliance': {'status': 'PASS', 'reason': 'Да', 'quote': 'Кот Тим спокоен.'},
                    'extraction_coverage': {'status': 'PASS', 'reason': 'Да'}}},
                {**common, 'role': 'style_reviewer', 'output': {'findings': []}},
            ]
            return literature.final_validate(db, p, scene['id'], scene['revision_id'], source, steps)
        assert verify('спокоен')['status'] == 'PASS'
        report = verify('устал')
        assert report['status'] == 'INCONCLUSIVE'
        assert 'new_fact_requires_review' in report['coverage']['not_run']
