"""Conservative, read-only correspondence of previously accepted assertions.

This checks exact reviewed assertions and their byte-for-byte quotations.  It
does not authorize acceptance, change canon, or prove semantic completeness.
"""

from .literature import digest

FIELDS = ("subject", "predicate", "value", "modality", "holder", "basis_event_id")


def _key(fact):
    values = tuple(getattr(fact, field, None) for field in FIELDS)
    if any(not isinstance(value, str) or not value.strip() for value in values[:4]):
        raise ValueError("unclassified_fact")
    if values[3:] != ("narrated_observation", None, None):
        raise ValueError("unsupported_fact_semantics")
    return values


def _evidence(fact, revision):
    quote = fact.quote
    start, end = fact.start_offset, fact.end_offset
    if (not isinstance(quote, str) or not quote or fact.quote_sha256 != digest(quote)
        or type(start) is not int or type(end) is not int or start < 0
        or end != start + len(quote) or revision.text[start:end] != quote
        or revision.text.count(quote) != 1):
        raise ValueError("invalid_quote")
    return {"revision_id": revision.id, "quote": quote, "quote_sha256": fact.quote_sha256,
            "start_offset": start, "end_offset": end}


def match(project_id, before, after, accepted, proposed):
    """Match one-to-one without changing either set or trusting fuzzy aliases.

    The caller must separately authenticate both extractions, check the scene
    and context, handle dependencies, and persist the result transactionally.
    """
    if before.id == after.id or before.scene_id != after.scene_id or after.parent_id != before.id:
        raise ValueError("revision_scope_mismatch")
    old, new = {}, {}
    for rows, dest, revision, status in ((accepted, old, before, "accepted"),
                                          (proposed, new, after, "proposal")):
        for fact in rows:
            if (fact.project_id != project_id or fact.source_revision_id != revision.id
                or fact.source_type != "model_extraction" or fact.status != status):
                raise ValueError("fact_scope_mismatch")
            key = _key(fact)
            if key in dest:
                raise ValueError("ambiguous_fact")
            dest[key] = (fact, _evidence(fact, revision))
    if not old:
        raise ValueError("no_accepted_facts")
    if old.keys() != new.keys():
        raise ValueError("facts_changed")
    result = []
    for key in sorted(old):
        original, old_evidence = old[key]
        proposal, new_evidence = new[key]
        if old_evidence["quote"] != new_evidence["quote"]:
            raise ValueError("quote_changed")
        result.append({"fact_id": original.id, "proposal_id": proposal.id,
                       "before": old_evidence, "after": new_evidence})
    return result


def match_carried(project_id, before, after, accepted, previous_proposals, proposed, previous_pairs):
    """Match through one already-verified predecessor without modifying facts."""
    from types import SimpleNamespace
    canonical = {item.id:item for item in accepted}
    previous = {item.id:item for item in previous_proposals}
    if (len(canonical) != len(accepted) or len(previous) != len(previous_proposals)
        or not isinstance(previous_pairs, list) or len(previous_pairs) != len(canonical)):
        raise ValueError('ambiguous_predecessor')
    views = []
    for pair in previous_pairs:
        if not isinstance(pair, dict):
            raise ValueError('invalid_predecessor')
        fact, prior = canonical.get(pair.get('fact_id')), previous.get(pair.get('proposal_id'))
        if (not fact or not prior or fact.project_id != project_id or fact.status != 'accepted'
            or fact.source_type != 'model_extraction' or prior.project_id != project_id
            or prior.source_revision_id != before.id or prior.status != 'proposal'
            or prior.source_type != 'model_extraction' or _key(fact) != _key(prior)
            or pair.get('after') != _evidence(prior, before)):
            raise ValueError('invalid_predecessor')
        views.append(SimpleNamespace(id=fact.id, project_id=project_id, status='accepted',
            source_type='model_extraction', source_revision_id=before.id,
            **{key:getattr(fact,key) for key in FIELDS}, quote=prior.quote,
            quote_sha256=prior.quote_sha256, start_offset=prior.start_offset, end_offset=prior.end_offset))
    if len({item.id for item in views}) != len(canonical):
        raise ValueError('ambiguous_predecessor')
    return match(project_id, before, after, views, proposed)
