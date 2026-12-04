"""Checked chronology carried from immutable audits into releases and archives."""

from fastapi import HTTPException


def require_coverage(manifest, report):
    from .book_audits import manifest_anchors, validate_anchor_coverage

    try:
        # A marker merely records provenance. Until independent audit reports
        # explicitly cover each intention, it must never authorise release,
        # including when it appears in an earlier release of the series.
        sources = [manifest, *(x["manifest"] for x in manifest.get("previous_releases", []))]
        for source in sources:
            intentions = source.get("accepted_intentions", [])
            if not isinstance(intentions, list) or intentions:
                raise ValueError("Intention coverage is not yet supported")
        anchors = manifest_anchors(manifest)
        issues, failed = validate_anchor_coverage(
            anchors, report.get("anchor_coverage", [])
        )
        if issues or failed:
            raise ValueError
        if anchors:
            for key in ("series_coverage", "chapter_coverage"):
                row = report[key]
                if row["status"] != "PASS" or not row["reason"].strip():
                    raise ValueError
            for source in [
                manifest,
                *(x["manifest"] for x in manifest.get("previous_releases", [])),
            ]:
                if not source.get("assertion_time_anchors"):
                    continue
                texts = {
                    (s["scene_id"], s["revision_id"]): s["text"]
                    for s in source["scenes"]
                }
                for a in source.get("assertion_time_anchors", []):
                    text = texts[a["scene_id"], a["revision_id"]]
                    if text.count(a["assertion"]["quote"]) != 1:
                        raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError(
            "Нет полного подтверждения временных привязок книги и серии"
        ) from exc


def validate_archive_release(release, audit, anchors, facts, revisions):
    from .assertion_anchors import assertion_fingerprint
    from .book_audits import manifest_anchors

    error = "Нарушена связь временных привязок выпуска с аудитом и исходными фактами"
    saved = release.manifest
    try:
        current = saved.get("assertion_time_anchors", [])
        if not isinstance(current, list):
            raise ValueError(error)
        if not current and (not audit or not manifest_anchors(audit.manifest)):
            return
        if not audit or audit.status not in ("PASS", "restored_unverified"):
            raise ValueError(error)
        frozen = audit.manifest
        if (
            current != frozen.get("assertion_time_anchors", [])
            or saved.get("audit_manifest_sha256") != audit.manifest_sha256
            or saved.get("audit_report") != audit.report
            or audit.report.get("manifest_sha256") != audit.manifest_sha256
            or audit.report.get("problems") != []
            or [(s["scene_id"], s["revision_id"], s["text"]) for s in saved["scenes"]]
            != [(s["scene_id"], s["revision_id"], s["text"]) for s in frozen["scenes"]]
            or saved["previous_releases"]
            != [
                {
                    k: x[k]
                    for k in (
                        "book_id",
                        "release_id",
                        "sha256",
                        "historical_source_id",
                        "quality",
                    )
                    if k in x
                }
                for x in frozen["previous_releases"]
            ]
        ):
            raise ValueError(error)
        require_coverage(frozen, audit.report)
        for item in current:
            a = anchors[item["id"]]
            fact = facts[item["fact_id"]]
            revision = revisions[a.revision_id]
            if (
                item["scene_id"] != a.scene_id
                or item["revision_id"] != a.revision_id
                or item["fingerprint"] != a.fingerprint
                or fact.status not in ("accepted", "superseded")
                or assertion_fingerprint(fact, revision) != a.fingerprint
                or item["assertion"]
                != {
                    key: getattr(fact, key)
                    for key in ("subject", "predicate", "value", "quote")
                }
                or type(item["version"]) is not int
                or not 1 <= item["version"] <= a.version
                or not item["justification"].strip()
                or (
                    a.version == item["version"]
                    and (
                        item["at"] != str(a.at)
                        or item["layer"] != a.layer
                        or item["calendar_id"] != a.calendar_id
                        or item["justification"] != a.justification
                    )
                )
            ):
                raise ValueError(error)
    except (HTTPException, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(error) from exc


def remap_anchors(db, original, mapped):
    from .assertion_anchors import assertion_fingerprint
    from .literature import Fact, Revision

    for old, new in zip(
        original.get("assertion_time_anchors", []),
        mapped.get("assertion_time_anchors", []),
    ):
        # Calendar names are literal user text, even if one happens to look like a UUID.
        new["calendar_id"] = old["calendar_id"]
        fact = db.get(Fact, new["fact_id"])
        revision = db.get(Revision, new["revision_id"])
        if not fact or not revision:
            raise ValueError("Не найден источник временной привязки")
        new["fingerprint"] = assertion_fingerprint(fact, revision)
