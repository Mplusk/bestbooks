"""Non-destructive, deterministic voice observations and scoped references."""

import re

from sqlalchemy import select

from . import literature

METHOD = "voice-observations-v1"
REFERENCE_METHOD = "accepted-same-scene-v1"
_WORDS = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)
_SENTENCES = re.compile(r"[^.!?…\r\n]+[.!?…]*")
_CLICHES = (
    "в мгновение ока", "не веря своим глазам", "сердце ушло в пятки",
    "затаив дыхание", "как по волшебству",
)
_STOPWORDS = frozenset({
    "без", "бы", "был", "была", "были", "было", "быть", "вам", "вас", "ведь", "вот", "все", "всё",
    "для", "его", "её", "ему", "еще", "ещё", "если", "есть", "же", "за", "из", "или", "им", "их",
    "как", "когда", "кто", "ли", "лишь", "мне", "может", "мы", "на", "над", "не", "нее", "ней", "нет",
    "ни", "но", "ну", "он", "она", "они", "оно", "от", "по", "под", "при", "про", "себе", "себя", "со",
    "так", "там", "тебе", "тебя", "тем", "то", "только", "тут", "ты", "уже", "хотя", "что", "чтобы", "это", "этот", "эта", "эти",
})


def observations(text):
    """Produce observations only: no scores, rewrites, acceptance or blocking."""
    sentences, tokenized = [], []
    for match in _SENTENCES.finditer(text):
        tokens = [(word.group().casefold(), match.start() + word.start(), match.start() + word.end())
                  for word in _WORDS.finditer(match.group())]
        token_count = len(tokens)
        if token_count:
            sentences.append({"start": match.start(), "end": match.end(), "words": token_count})
            tokenized.append(tokens)
    occurrences = []
    for phrase in _CLICHES:
        for match in re.finditer(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.IGNORECASE):
            occurrences.append({"phrase": text[match.start():match.end()], "start": match.start(), "end": match.end()})
    words = list(_WORDS.finditer(text))
    repeats = []
    for left, right in zip(words, words[1:]):
        between = text[left.end():right.start()]
        if (between.isspace() and left.group().casefold() == right.group().casefold()):
            repeats.append({"start": left.start(), "end": right.end(), "text": text[left.start():right.end()]})
    lengths = [sentence["words"] for sentence in sentences]
    short_count = sum(length <= 3 for length in lengths)
    long_count = sum(length >= 30 for length in lengths)
    adjacent_sentences = []
    for left, right in zip(tokenized, tokenized[1:]):
        seen = set()
        left_words = {word: (start, end) for word, start, end in left if len(word) >= 3 and word not in _STOPWORDS}
        for word, start, end in right:
            if word in left_words and word not in seen:
                previous = left_words[word]
                adjacent_sentences.append({"word": word, "first": {"start": previous[0], "end": previous[1]},
                                           "second": {"start": start, "end": end}})
                seen.add(word)
                if len(adjacent_sentences) >= 30:
                    break
        if len(adjacent_sentences) >= 30:
            break
    return {"method": METHOD, "sentence_count": len(sentences),
            "mean_sentence_words": sum(lengths) / len(lengths) if lengths else None,
            "short_sentence_count": short_count, "long_sentence_count": long_count,
            "short_sentence_fraction": short_count / len(lengths) if lengths else None,
            "long_sentence_fraction": long_count / len(lengths) if lengths else None,
            "long_sentences": [sentence for sentence in sentences if sentence["words"] >= 30][:30],
            "possible_cliches": occurrences[:30], "adjacent_repeated_words": repeats[:30],
            "adjacent_sentence_repetitions": adjacent_sentences,
            "limitations": "Наблюдения не являются ошибками: повтор, штамп и ритм могут быть намеренными."}


def accepted_reference(db, project_id, scene_id, branch_id, source):
    """Only this scene's immutable accepted main-branch text; no other context."""
    from .branches import Branch, BranchHead, CanonCommit
    project = db.get(literature.Project, project_id)
    scene = db.get(literature.Scene, scene_id)
    if not project or project.restored_unverified or not scene or scene.project_id != project_id:
        return None
    branch = db.scalar(select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True)))
    if not branch or (branch_id and branch_id != branch.id):
        return None
    head = db.get(BranchHead, (branch.id, scene_id))
    revision = db.get(literature.Revision, source.get("scene_revision_id"))
    if (not revision or revision.scene_id != scene_id or not head
        or scene.accepted_revision_id != revision.id or head.accepted_revision_id != revision.id
        or revision.text != source.get("text") or revision.sha256 != literature.digest(revision.text)):
        return None
    cursor, visited, accepted = branch.canon_head_id, set(), None
    while cursor and cursor not in visited:
        visited.add(cursor)
        commit = db.get(CanonCommit, cursor)
        if (not commit or commit.project_id != project_id or commit.branch_id != branch.id
            or not isinstance(commit.snapshot, dict) or not isinstance(commit.snapshot.get(scene_id), dict)
            or commit.snapshot[scene_id].get("accepted_revision_id") != revision.id):
            return None
        if commit.scene_id == scene_id and commit.revision_id == revision.id:
            accepted = commit
            break
        cursor = commit.parent_id
    validation = db.get(literature.Validation, accepted.validation_id) if accepted else None
    if (not accepted or not validation or validation.status != "PASS"
        or validation.project_id != project_id or validation.scene_id != scene_id
        or validation.revision_id != revision.id
        or not isinstance(validation.coverage, dict) or validation.coverage.get("kind") != "final_validation"
        or accepted.snapshot.get(scene_id, {}).get("accepted_revision_id") != revision.id):
        return None
    snippets = []
    for match in _SENTENCES.finditer(revision.text):
        literal = match.group().strip()
        start = revision.text.find(literal, match.start(), match.end()) if literal else -1
        if (20 <= len(literal) <= 220 and len(_WORDS.findall(literal)) >= 5
            and revision.text.count(literal) == 1 and start >= 0):
            snippets.append({"quote": literal, "start": start, "end": start + len(literal)})
    if len(snippets) < 2:
        return None
    if len(snippets) > 3:
        snippets = [snippets[0], snippets[len(snippets) // 2], snippets[-1]]
    return {"method": REFERENCE_METHOD, "scene_id": scene_id, "revision_id": revision.id,
            "revision_sha256": revision.sha256, "samples": snippets}


def comparison_reference(reference, first, second, source):
    """Use only unchanged unique fragments equally present in both blind versions."""
    if (not isinstance(reference, dict) or reference.get("method") != REFERENCE_METHOD
        or reference.get("scene_id") != source.get("scene_id")
        or reference.get("revision_id") != source.get("scene_revision_id")
        or not isinstance(source.get("text"), str)
        or reference.get("revision_sha256") != literature.digest(source["text"])):
        return None
    samples = reference.get("samples")
    if not isinstance(samples, list):
        return None
    retained = [sample for sample in samples if isinstance(sample, dict)
                and isinstance(sample.get("quote"), str) and sample["quote"]
                and type(sample.get("start")) is int and type(sample.get("end")) is int
                and 0 <= sample["start"] < sample["end"] <= len(source["text"])
                and source["text"][sample["start"]:sample["end"]] == sample["quote"]
                and first.count(sample["quote"]) == second.count(sample["quote"]) == 1]
    if len(retained) < 2:
        return None
    # Source IDs, hashes and offsets stay in the frozen run, not the blind
    # comparison: even offsets or original ordering could reveal which side
    # is the original when the candidate reorders the same passages.
    retained.sort(key=lambda item: item["quote"])
    return {"method": REFERENCE_METHOD, "samples": [{"quote": item["quote"]} for item in retained[:3]],
            "guidance": "Это совпадающие фрагменты принятой сцены, а не указание копировать их. Сохраняй живой голос и намеренные особенности; если пример неуместен, не используй его."}


def frozen_reference_current(db, run):
    reference = run.routing.get("voice_reference")
    if reference is None:
        return True
    origin = reference_source(db, run)
    if origin is None:
        return False
    return (literature.manifest_hash(reference) == run.routing.get("voice_reference_sha256")
            and accepted_reference(db, run.project_id, run.scene_id, run.source.get("branch_id"), origin) == reference)


def reference_source(db, run):
    """Resolve the immutable accepted base, even after a provisional edit."""
    reference = run.routing.get("voice_reference") or {}
    if not isinstance(reference, dict):
        return None
    revision = db.get(literature.Revision, reference.get("revision_id"))
    if (not revision or revision.scene_id != run.scene_id
        or reference.get("scene_id") != run.scene_id
        or revision.sha256 != literature.digest(revision.text)
        or reference.get("revision_sha256") != revision.sha256):
        return None
    return {"scene_id": run.scene_id, "scene_revision_id": revision.id, "text": revision.text}


def approved_previous_examples(db, project_id, scene_id, source, summaries):
    """Use only already disclosed approved style samples with proven earlier source."""
    from . import semantic, style
    from .branches import Branch
    from .writer_context import _accepted_revision

    project = db.get(literature.Project, project_id)
    target = db.get(literature.Scene, scene_id)
    target_scope = db.get(semantic.SceneScope, scene_id)
    branch = db.scalar(select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True)))
    frame = source.get("world", {}).get("frame") or {}
    if (not project or project.restored_unverified or not target or target.project_id != project_id
        or not branch or source.get("branch_id") or not target_scope or not target_scope.pov_id
        or target_scope.at is None or target_scope.reading_order is None
        or frame.get("pov_id") != target_scope.pov_id or frame.get("at") != target_scope.at
        or frame.get("reading_order") != target_scope.reading_order or frame.get("layer") != target_scope.layer
        or (frame.get("calendar_id") or "story") != (target_scope.calendar_id or "story")):
        return None
    profile = style.scene_style(db, project_id, scene_id)
    saved = source.get("style_cards") or {}
    if (not isinstance(summaries, list) or not isinstance(saved, dict)
        or not profile["source_revisions"] or saved.get("source_revisions") != profile["source_revisions"]
        or saved.get("samples") != profile["samples"]):
        return None
    candidates = []
    for item in summaries:
        if not isinstance(item, dict):
            return None
        old = db.get(literature.Scene, item.get("scene_id"))
        scope = db.get(semantic.SceneScope, old.id) if old else None
        if (not old or old.id == scene_id or old.project_id != project_id or old.book_id != target.book_id
            or not scope or scope.project_id != project_id or scope.pov_id != target_scope.pov_id
            or scope.at is None or scope.at > target_scope.at or scope.reading_order is None
            or scope.reading_order >= target_scope.reading_order or scope.layer != target_scope.layer
            or (scope.calendar_id or "story") != (target_scope.calendar_id or "story")):
            return None
        rev = _accepted_revision(db, project_id, branch, old)
        if not rev or rev.id != item.get("revision_id") or rev.sha256 != item.get("sha256"):
            return None
        candidates.append((old, rev))
    if not candidates or len({rev.id for _, rev in candidates}) != len(candidates):
        return None
    examples, used = [], set()
    for sample in profile["samples"]:
        if not isinstance(sample, dict):
            return None
        card = db.get(style.StyleCard, sample.get("revision_id"))
        disclosed = {k: v for k, v in sample.items() if k != "revision_id"}
        if (not card or card.project_id != project_id or not card.approved_at
            or card.id not in profile["source_revisions"] or not sample.get("rights_confirmed")
            or not isinstance(card.samples, list) or disclosed not in card.samples
            or not isinstance(sample.get("text"), str)):
            return None
        matches = [(scene, rev) for scene, rev in candidates if rev.text.count(sample["text"]) == 1]
        if len(matches) != 1:
            continue
        old, rev = matches[0]
        for match in _SENTENCES.finditer(sample["text"]):
            quote = match.group().strip()
            if (not 20 <= len(quote) <= 220 or len(_WORDS.findall(quote)) < 5
                or quote in used or rev.text.count(quote) != 1):
                continue
            start = rev.text.index(quote)
            examples.append({"quote": quote, "scene_id": old.id, "revision_id": rev.id,
                             "revision_sha256": rev.sha256, "card_revision_id": card.id,
                             "start": start, "end": start + len(quote)})
            used.add(quote)
            if len(examples) == 3:
                break
        if len(examples) == 3:
            break
    if len(examples) < 2:
        return None
    return {"method": "approved-previous-voice-v1", "samples": examples,
            "guidance": "Это уже утверждённые образцы голоса, а не требование копировать текст. Если образец не подходит новой сцене, не используй его."}


def disclosed_approved_examples(reference, source):
    """Only quotes already present in disclosed style cards; omit provenance metadata."""
    if not isinstance(reference, dict) or reference.get("method") != "approved-previous-voice-v1":
        return None
    style_cards = source.get("style_cards") or {}
    cards = style_cards.get("samples", []) if isinstance(style_cards, dict) else []
    allowed = [item["text"] for item in cards if isinstance(item, dict)
               and item.get("rights_confirmed") is True and isinstance(item.get("text"), str)]
    samples = reference.get("samples")
    if not isinstance(samples, list):
        return None
    quotes = [item.get("quote") for item in samples if isinstance(item, dict)]
    if (len(quotes) not in (2, 3)
        or any(not isinstance(quote, str) or not quote or len(quote) > 220 for quote in quotes)):
        return None
    if (len(set(quotes)) != len(quotes) or any(not any(quote in text for text in allowed) for quote in quotes)):
        return None
    return {"method": reference["method"], "samples": [{"quote": quote} for quote in sorted(quotes)],
            "guidance": "Это уже утверждённые примеры голоса, а не требование копировать текст. Пропусти неуместные."}


def previous_examples_current(db, run):
    if run.routing.get("voice_precheck_method") != METHOD:
        return True
    if "review_voice_context" in run.routing:
        context = run.routing["review_voice_context"]
        if (not isinstance(context, dict) or set(context) != {"method", "prior_scene_summaries", "approved_voice_examples"}
            or context.get("method") != "review-voice-context-v1" or not context.get("approved_voice_examples")
            or literature.manifest_hash(context) != run.routing.get("review_voice_context_sha256")):
            return False
    else:
        context = run.routing.get("writer_context") or {}
        if not isinstance(context, dict):
            return False
        if not context.get("approved_voice_examples"):
            return True
        if literature.manifest_hash(context) != run.routing.get("writer_context_sha256"):
            return False
    return approved_previous_examples(db, run.project_id, run.scene_id, run.source,
                                      context.get("prior_scene_summaries")) == context["approved_voice_examples"]


def build_review_voice_context(db, project_id, scene_id, branch_id, source):
    """Freeze only already-disclosed, scope-checked prior voice examples."""
    from .writer_context import build
    writer = build(db, project_id, scene_id, branch_id, source)
    examples = writer.get("approved_voice_examples")
    if not examples:
        return None
    prior = [{key: item[key] for key in ("scene_id", "revision_id", "sha256")}
             for item in writer.get("prior_scene_summaries", [])]
    return {"method": "review-voice-context-v1", "prior_scene_summaries": prior,
            "approved_voice_examples": examples}
