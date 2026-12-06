"""Check only the review-resume flag; never print the compose environment."""
import json
import sys


def check(compose, expected, chain_expected='false'):
    if expected not in {'true', 'false'} or chain_expected not in {'true','false'}:
        raise ValueError('Ожидалось true или false')
    services = compose.get('services', {})
    for service in ('api', 'worker', 'scheduler'):
        environment = services.get(service, {}).get('environment', {})
        if (not isinstance(environment, dict) or environment.get('BOOKFACTORY_REVIEW_REUSE_ENABLED') != expected
            or environment.get('BOOKFACTORY_REVIEW_REUSE_CHAIN_ENABLED') != chain_expected):
            raise ValueError(f'Несогласованная настройка review reuse: {service}')


if __name__ == '__main__':
    try:
        check(json.load(sys.stdin), sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else 'false')
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise SystemExit(str(exc)) from exc
