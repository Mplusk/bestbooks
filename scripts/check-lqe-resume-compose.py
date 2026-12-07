"""Check only the experimental LQE flag; never print the environment."""
import json
import sys


def check(compose, expected):
    if expected not in {'true','false'}:
        raise ValueError('Ожидалось true или false')
    services=compose.get('services',{})
    for service in ('api','worker','scheduler'):
        environment=services.get(service,{}).get('environment',{})
        if not isinstance(environment,dict) or environment.get('BOOKFACTORY_LQE_RESUME_ENABLED')!=expected:
            raise ValueError(f'Несогласованная настройка литературного продолжения: {service}')


if __name__=='__main__':
    try:
        check(json.load(sys.stdin),sys.argv[1])
    except (ValueError,KeyError,IndexError,TypeError) as exc:
        raise SystemExit(str(exc)) from exc
