import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
import pytest
from fastapi import HTTPException
from types import SimpleNamespace
from bookfactory.editor import text_doc, validate_document
from bookfactory.style import combine, metrics, copied_phrases


def test_rich_document_rejects_unsupported_nodes_and_inconsistent_text():
    doc = text_doc("Север\nВетер", "r")
    doc["content"][0]["content"][0]["marks"] = [{"type": "italic"}]
    assert validate_document(doc, "Север\nВетер") == doc
    assert text_doc("Север\nВетер", "r") == text_doc("Север\nВетер", "r")
    with pytest.raises(HTTPException):
        validate_document(doc, "Другой текст")
    doc["content"][1]["content"] = [{"type": "image", "attrs": {"src": "example"}}]
    with pytest.raises(HTTPException):
        validate_document(doc, "Север\nВетер")


def test_locked_style_inheritance_and_source_backed_sample_match():
    a = SimpleNamespace(
        id="1", fields={"pov": "ограниченное третье лицо"}, locks=["pov"], samples=[]
    )
    b = SimpleNamespace(id="2", fields={"pov": "всеведущий"}, locks=[], samples=[])
    with pytest.raises(HTTPException):
        combine([a, b])
    sample = "Сначала он поднял перчатку затем провёл ладонью по краю узкой деревянной лестницы возле поворота"
    assert (
        copied_phrases(
            "Утро. " + sample + ".", [{"source": "Эталон", "revision_id": "1", "text": sample}]
        )[0]["source"]
        == "Эталон"
    )
    assert metrics("— Добрый вечер.\nОн вошёл.")["dialogue_paragraphs"] == 1
