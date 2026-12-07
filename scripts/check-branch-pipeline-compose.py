"""Check only the branch pipeline switch; do not print the environment."""
import json
import sys


def check(compose, expected, flag='BOOKFACTORY_BRANCH_PIPELINE_ENABLED'):
    if flag not in {'BOOKFACTORY_BRANCH_PIPELINE_ENABLED', 'BOOKFACTORY_BRANCH_SPECIALISTS_ENABLED'}:
        raise ValueError('Неизвестный флаг')
    if expected not in {'true', 'false'}:
        raise ValueError('Ожидалось true или false')
    for service in ('api', 'worker', 'scheduler'):
        environment = compose.get('services', {}).get(service, {}).get('environment', {})
        if not isinstance(environment, dict) or environment.get(flag) != expected:
            raise ValueError(f'Несогласованная настройка конвейера ветки: {service}')


if __name__ == '__main__':
    try:
        check(json.load(sys.stdin), sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else 'BOOKFACTORY_BRANCH_PIPELINE_ENABLED')
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise SystemExit(str(exc)) from exc
