import copy
import os

import pytest
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")

def test_chain_snapshot_checks_project_records_parents_and_nested_data(isolated_engine):
    from bookfactory import canonical_chain_snapshot as chain
    from bookfactory.branches import CanonCommit
    from bookfactory.literature import Validation
    from test_omission_canon_e2e import _admit, _prepare
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        head_id = _admit(db, _prepare(db))
        snapshot = chain.capture_chain(db, "p", head_id)
        assert set(snapshot["data"]["records"]["commit"]) == {"head", head_id}
        all_ids = {key for entries in snapshot["data"]["records"].values() for key in entries}
        identity = {key: key for key in all_ids | {"p"}}
        assert chain.verify_chain_mapping(db, "p", snapshot, identity)

        missing = dict(identity)
        del missing["head"]
        with pytest.raises(ValueError):
            chain.verify_chain_mapping(db, "p", snapshot, missing)
        bad_project = dict(identity, p="wrong-project")
        with pytest.raises(ValueError):
            chain.verify_chain_mapping(db, "p", snapshot, bad_project)
        duplicate = dict(identity, head=head_id)
        with pytest.raises(ValueError):
            chain.verify_chain_mapping(db, "p", snapshot, duplicate)

        report = db.get(Validation, db.get(CanonCommit, head_id).validation_id)
        coverage = copy.deepcopy(report.coverage)
        report.coverage = {**coverage, "forged": True}
        db.flush()
        with pytest.raises(ValueError):
            chain.verify_chain_mapping(db, "p", snapshot, identity)
        report.coverage = coverage
        commit = db.get(CanonCommit, head_id)
        commit.parent_id = None
        db.flush()
        with pytest.raises(ValueError):
            chain.verify_chain_mapping(db, "p", snapshot, identity)


def test_chain_snapshot_rejects_cycles(isolated_engine):
    from bookfactory import canonical_chain_snapshot as chain
    from bookfactory.branches import CanonCommit
    from test_omission_canon_e2e import _prepare
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        _prepare(db)
        db.get(CanonCommit, "head").parent_id = "head"
        db.flush()
        with pytest.raises(ValueError, match="цикл"):
            chain.capture_chain(db, "p", "head")


def test_chain_snapshot_checks_two_restored_project_copies(isolated_engine):
    from bookfactory import canonical_chain_snapshot as chain, literature
    from bookfactory.archive_full import remap_refs
    from bookfactory.branches import Branch, CanonCommit
    from test_omission_canon_e2e import _admit, _prepare

    models = {"scene": literature.Scene, "revision": literature.Revision,
              "branch": Branch, "validation": literature.Validation,
              "fact": literature.Fact, "commit": CanonCommit}
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        original_head = _admit(db, _prepare(db))
        original = chain.capture_chain(db, "p", original_head)

        def restore(source):
            data = source["data"]
            ids = {identifier for rows in data["records"].values() for identifier in rows}
            ids |= {data["project_id"]}
            ids |= {row["book_id"] for row in data["records"]["scene"].values()}
            # Use the same 36-character identifiers as the real importer.
            mapping = {identifier: literature.uid() for identifier in ids}
            db.add(literature.Project(id=mapping[data["project_id"]], title="копия", wizard_config={}))
            db.flush()
            for book_id in {row["book_id"] for row in data["records"]["scene"].values()}:
                db.add(literature.Book(id=mapping[book_id], project_id=mapping[data["project_id"]], title="копия"))
            db.flush()
            for kind, model in models.items():
                for record in data["records"][kind].values():
                    db.add(model(**remap_refs(record, mapping)))
                db.flush()
            return mapping

        first_map = restore(original)
        assert chain.verify_chain_mapping(db, first_map["p"], original, first_map)
        first = chain.capture_chain(db, first_map["p"], first_map[original_head])
        second_map = restore(first)
        composed = {key: second_map[value] for key, value in first_map.items()}
        assert chain.verify_chain_mapping(db, composed["p"], original, composed)
        wrong_type = dict(composed)
        wrong_type[original_head], wrong_type["s"] = wrong_type["s"], wrong_type[original_head]
        with pytest.raises(ValueError):
            chain.verify_chain_mapping(db, composed["p"], original, wrong_type)
