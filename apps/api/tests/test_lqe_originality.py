import os

from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory import literature as lit
from bookfactory.lqe_originality import Corpus, check, cosine, matches


def test_unicode_and_similarity():
    a = "Один два три четыре пять шесть семь восемь девять десять."
    b = "🌌 " + a.lower()
    rows, cut = matches([dict(book_id="a", text=a), dict(book_id="b", text=b)], "a")
    assert len(rows) == 1 and not cut and rows[0]["kind"] == "words"
    hit = rows[0]["b"]
    assert b[hit["start"] : hit["end"]] == hit["quote"] and hit["start"] == 2
    assert cosine([1, 0], [1, 0]) == 1 and cosine([0], [1]) is None


def test_scope(isolated_engine):
    with Session(isolated_engine) as db:
        text = "Над рекой стоял тихий туман и по воде плыли листья."
        for title in ["Первая", "Вторая"]:
            p = lit.create_project(lit.ProjectCreate(title=title), db)["id"]
            b = lit.create_book(p, lit.BookCreate(title=title), db)["id"]
            lit.create_scene(p, b, lit.SceneCreate(title=title, text=text), db)
        report = check(p, b, Corpus(), db)
        assert report["matches"] == [] and report["external_originality"] == "NOT_RUN"
        assert (
            check(p, b, Corpus(other_projects=True), db)["matches"][0]["kind"]
            == "exact"
        )
        assert (
            check(p, b, Corpus(reference=text), db)["matches"][0]["b"]["title"]
            == "Эталон автора"
        )
