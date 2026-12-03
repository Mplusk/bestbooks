import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
import base64
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from fastapi import HTTPException
from bookfactory import providers as p


@pytest.fixture
def catalog(isolated_engine, monkeypatch):
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    monkeypatch.setattr(p, "SessionLocal", factory)
    monkeypatch.setenv("APP_SECRET", base64.urlsafe_b64encode(os.urandom(32)).decode())
    clock = [100000]
    monkeypatch.setattr(p, "now", lambda: clock[0])
    rows = {}

    class API:
        def __init__(self, id):
            self.id = id

        def close(self):
            pass

        def list_models(self):
            for entry in rows[self.id]:
                if isinstance(entry, Exception):
                    raise entry
                if callable(entry):
                    entry()
                    continue
                yield entry, entry, {}, [], None, None

    monkeypatch.setattr(p, "adapter", lambda c: API(c.id))

    def create(kind):
        with factory() as db:
            return p.connect(p.Connect(provider=kind, name=kind, api_key="fixture-only-key"), db)[
                "id"
            ]

    def sync(id, data):
        clock[0] += 1000
        with factory.begin() as db:
            db.get(p.Connection, id).due = 0
        rows[id] = data
        p.sync_one(id)

    return factory, create, sync, clock


def test_full_catalog_publication_missing_and_reappearance(catalog):
    dbs, create, sync, _ = catalog
    id = create("openai")
    sync(id, ["one", "one", "two"])
    with dbs() as db:
        assert len(list(db.scalars(select(p.Catalog)))) == 2
    sync(id, ["three", TimeoutError()])
    with dbs() as db:
        assert db.get(p.Catalog, (id, "two")).state == "available"
        assert not db.get(p.Catalog, (id, "three"))
        assert db.get(p.Connection, id).status == "error"
    sync(id, ["one", "three"])
    with dbs() as db:
        assert db.get(p.Catalog, (id, "two")).state == "not_listed"
    sync(id, ["one", "three"])
    with dbs() as db:
        assert db.get(p.Catalog, (id, "two")).state == "missing_from_catalog"
    sync(id, ["two"])
    with dbs() as db:
        assert db.get(p.Catalog, (id, "two")).state == "available"


def test_rotated_key_discards_old_generation(catalog):
    dbs, create, sync, _ = catalog
    id = create("openai")
    sync(id, ["before"])

    def rotate():
        with dbs() as db:
            p.rotate(id, p.Rotate(api_key="different-test-key"), db)

    sync(id, ["leaked-model", rotate])
    with dbs() as db:
        assert db.get(p.Connection, id).generation == 2
        assert db.get(p.Catalog, (id, "before")).state == "stale"
        assert not db.get(p.Catalog, (id, "leaked-model"))
    sync(id, ["after"])
    with dbs() as db:
        assert db.get(p.Catalog, (id, "after")).state == "available"


def test_catalog_exposes_incompatible_methods_and_probe_rejects_them(catalog):
    dbs, create, sync, _ = catalog
    id = create("gemini")
    sync(id, ["vector-only"])
    with dbs.begin() as db:
        db.get(p.Catalog, (id, "vector-only")).methods = ["embedContent", "countTokens"]
    with dbs() as db:
        item = p.models(id, limit=200, offset=0, db=db)["items"][0]
        assert item["compatibility"]["generation"]["state"] == "unsupported"
        assert item["compatibility"]["embeddings"]["state"] == "unknown"
        with pytest.raises(HTTPException) as error:
            p.probe(
                id, p.Probe(model="vector-only", operation="text", family="generateContent"), db
            )
        assert error.value.status_code == 409


def test_five_presets_are_explicit_and_models_are_scoped(catalog):
    dbs, create, sync, _ = catalog
    first, second = create("openai"), create("gemini")
    sync(first, ["same", "open-only"])
    sync(second, ["same"])
    with dbs() as db:
        for preset in p.PRESETS:
            writer = first if preset in {"openai", "openai_gemini", "custom"} else second
            reviewer = second if preset in {"gemini", "openai_gemini"} else first
            if preset == "gemini_openai":
                reviewer = first
            saved = p.set_routing(
                p.RoutingInput(
                    preset=preset,
                    bindings={
                        "writer": {"model": "same", "connection_id": writer},
                        "continuity_reviewer": {"model": "same", "connection_id": reviewer},
                    },
                ),
                db,
            )
            assert (
                saved["preset"] == preset and saved["bindings"]["writer"]["connection_id"] == writer
            )
        with pytest.raises(HTTPException):
            p.set_routing(
                p.RoutingInput(
                    preset="custom",
                    bindings={"writer": {"model": "open-only", "connection_id": second}},
                ),
                db,
            )
        with pytest.raises(HTTPException):
            p.set_routing(
                p.RoutingInput(
                    preset="openai_gemini",
                    bindings={
                        "writer": {
                            "model": "same",
                            "connection_id": first,
                            "fallbacks": [
                                {
                                    "model": "same",
                                    "connection_id": second,
                                    "reasons": ["rate_limit"],
                                }
                            ],
                        }
                    },
                ),
                db,
            )
