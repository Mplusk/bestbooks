from types import SimpleNamespace

import pytest

from bookfactory.editor import text_doc
from bookfactory.lqe_edits import edited_document, Patch


def test_reviewed_patches_preserve_format_and_leave_source_immutable():
    doc = text_doc("Title\nRed and blue", "demo")
    heading, body = doc["content"]
    heading["type"] = "heading"
    heading["attrs"]["level"] = 2
    body["content"][0]["marks"] = [{"type": "italic"}]
    rev = SimpleNamespace(text="Title\nRed and blue", document=doc)
    changes = [Patch(original="Red", replacement="Green"), Patch(original="blue", replacement="gold")]
    saved = edited_document(rev, changes, "Title\nGreen and gold")
    assert saved["content"][0] == heading
    assert saved["content"][1]["attrs"] == body["attrs"]
    assert saved["content"][1]["content"][0]["marks"] == [{"type": "italic"}]
    assert body["content"][0]["text"] == "Red and blue"
    with pytest.raises(ValueError):
        edited_document(rev, [Patch(original="Title\nRed", replacement="One")], "One and blue")
