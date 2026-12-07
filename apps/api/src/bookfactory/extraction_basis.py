"""Restrict extraction to already disclosed knowledge-event IDs."""

import copy

METHOD = 'visible-knowledge-basis-v1'
PREDICATES = {'knows', 'holds_clue', 'inferred'}
INSTRUCTION = (
    'В basis_event_id копируй только id из доступные_основания_знания, если это точное основание. '
    'Без такого основания укажи null. Номера фрагментов относятся к source_quote_id, '
    'а события, впервые описанные в этой сцене, ещё не имеют зарегистрированного id.'
)


def visible_events(source):
    return [event for event in source.get('world', {}).get('states', [])
            if event.get('predicate') in PREDICATES]


def allowed_ids(source, configuration):
    if configuration.get('extraction_basis_method') != METHOD:
        return None
    return frozenset(event['id'] for event in visible_events(source)
                     if isinstance(event.get('id'), str) and event['id'])


def restrict(schema, source, configuration):
    allowed = allowed_ids(source, configuration)
    if allowed is None:
        return schema
    constrained = copy.deepcopy(schema)
    properties = constrained['$defs']['Assertion']['properties']
    if allowed:
        properties['basis_event_id'] = {'anyOf': [
            {'type': 'string', 'enum': sorted(allowed)}, {'type': 'null'},
        ]}
    else:
        properties['basis_event_id'] = {'type': 'null'}
    return constrained
