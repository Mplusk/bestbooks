"""Portable, narrowly verifiable identity for a cited extraction omission.

This isolated format does not grant canon admission or replace the existing
retry guard. It supports only unchanged, unique quotations across revisions.
"""

import hashlib
import json


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _evidence(project_id, scene_id, revision, start, end):
    from .literature import digest
    text = revision.text
    if (not isinstance(project_id, str) or not project_id or not isinstance(scene_id, str) or not scene_id
        or revision.scene_id != scene_id or not isinstance(revision.id, str) or not revision.id
        or not isinstance(text, str) or digest(text) != revision.sha256
        or type(start) is not int or type(end) is not int or start < 0 or end <= start or end > len(text)):
        raise ValueError("Invalid issue source")
    quote = text[start:end]
    if not quote.strip() or text.count(quote) != 1:
        raise ValueError("Issue quotation is not unique")
    source = {"project_id": project_id, "scene_id": scene_id, "revision_id": revision.id,
              "revision_sha256": revision.sha256, "start": start, "end": end, "quote": quote}
    raw_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if raw_hash != revision.sha256:
        source["revision_hash_method"] = "normalized-and-raw-v1"
        source["revision_raw_sha256"] = raw_hash
    return source


def open_omission(project_id, scene_id, revision, start, end):
    source = _evidence(project_id, scene_id, revision, start, end)
    root = {"kind": "extraction_omission", "source": source}
    return {"id": _hash(root), "root": root, "links": []}


def verify(lineage, project_id, scene_id, revisions):
    """Check all saved links against caller-supplied immutable scene revisions."""
    if not isinstance(lineage, dict) or set(lineage) != {"id", "root", "links"}:
        raise ValueError("Invalid issue record")
    root, links = lineage["root"], lineage["links"]
    if (not isinstance(root, dict) or set(root) != {"kind", "source"}
        or root["kind"] != "extraction_omission" or not isinstance(links, list)
        or lineage["id"] != _hash(root)):
        raise ValueError("Invalid issue identity")
    last_hash, seen, quote = _hash(root), set(), None
    for position, item in enumerate([root["source"], *links]):
        if not isinstance(item, dict):
            raise ValueError("Invalid issue link")
        source = item if position == 0 else item.get("source")
        keys = {"project_id", "scene_id", "revision_id", "revision_sha256", "start", "end", "quote"}
        if not isinstance(source, dict) or set(source) not in (
            keys, keys | {"revision_hash_method", "revision_raw_sha256"}
        ):
            raise ValueError("Invalid issue source")
        revision = revisions.get(source["revision_id"])
        if revision is None or source != _evidence(project_id, scene_id, revision, source["start"], source["end"]):
            raise ValueError("Unverified issue source")
        if source["revision_id"] in seen or (quote is not None and source["quote"] != quote):
            raise ValueError("Issue source differs or repeats")
        if position and (set(item) != {"previous_hash", "source"} or item["previous_hash"] != last_hash):
            raise ValueError("Broken issue chain")
        seen.add(source["revision_id"])
        quote = source["quote"]
        if position:
            last_hash = _hash(item)
    return lineage["id"]


def extend(lineage, project_id, scene_id, revisions, revision, start, end):
    verify(lineage, project_id, scene_id, revisions)
    if revision.id in revisions:
        raise ValueError("Revision already present")
    source = _evidence(project_id, scene_id, revision, start, end)
    previous = lineage["links"][-1] if lineage["links"] else lineage["root"]
    result = {"id": lineage["id"], "root": lineage["root"],
              "links": [*lineage["links"], {"previous_hash": _hash(previous), "source": source}]}
    verify(result, project_id, scene_id, {**revisions, revision.id: revision})
    return result
