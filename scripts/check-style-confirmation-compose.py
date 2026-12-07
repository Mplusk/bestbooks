"""Check only the style confirmation switch; do not print the environment."""
import json
import sys


def check(compose, expected):
    if expected not in {'true','false'}:
        raise ValueError('Ожидалось true или false')
    for service in ('api','worker','scheduler'):
        environment=compose.get('services',{}).get(service,{}).get('environment',{})
        if not isinstance(environment,dict) or environment.get('BOOKFACTORY_STYLE_CONFIRMATION_ENABLED')!=expected:
            raise ValueError(f'Несогласованная настройка подтверждения стиля: {service}')


if __name__=='__main__':
    try:
        check(json.load(sys.stdin),sys.argv[1])
    except (ValueError,KeyError,IndexError,TypeError) as exc:
        raise SystemExit(str(exc)) from exc
