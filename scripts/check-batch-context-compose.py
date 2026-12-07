"""Verify consistent opt-in; never print connection settings."""
import json
import sys

def check(compose, expected):
    if expected not in {'true', 'false'}:
        raise ValueError('Expected true or false')
    for service in ('api', 'worker', 'scheduler'):
        env = compose.get('services', {}).get(service, {}).get('environment', {})
        if not isinstance(env, dict) or env.get('BOOKFACTORY_BATCH_CONTEXT_ENABLED') != expected:
            raise ValueError(f'Inconsistent batch context setting: {service}')

if __name__ == '__main__':
    try:
        check(json.load(sys.stdin), sys.argv[1])
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise SystemExit(str(exc)) from exc
