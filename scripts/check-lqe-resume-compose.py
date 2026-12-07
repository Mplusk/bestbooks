"""Check only the experimental LQE flag; never print the environment."""
import json
import sys


def check(compose, expected, auto_expected='false'):
    if expected not in {'true','false'} or auto_expected not in {'true','false'}:
        raise ValueError('Ожидалось true или false')
    services=compose.get('services',{})
    for service in ('api','worker','scheduler'):
        environment=services.get(service,{}).get('environment',{})
        if (not isinstance(environment,dict) or environment.get('BOOKFACTORY_LQE_RESUME_ENABLED')!=expected
            or environment.get('BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED')!=auto_expected):
            raise ValueError(f'Несогласованная настройка литературного продолжения: {service}')


if __name__=='__main__':
    try:
        check(json.load(sys.stdin),sys.argv[1],sys.argv[2] if len(sys.argv)>2 else 'false')
    except (ValueError,KeyError,IndexError,TypeError) as exc:
        raise SystemExit(str(exc)) from exc
