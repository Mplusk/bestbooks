"""Check the editor switch without displaying the rest of the environment."""
import json
import sys


def check(compose, expected, expected_original='false'):
    if expected not in {'true','false'} or expected_original not in {'true','false'}:
        raise ValueError('Ожидалось true или false')
    for service in ('api','worker','scheduler'):
        environment=compose.get('services',{}).get(service,{}).get('environment',{})
        if not isinstance(environment,dict) or environment.get('BOOKFACTORY_EDITOR_PIPELINE_ENABLED')!=expected:
            raise ValueError(f'Несогласованная настройка редакторского конвейера: {service}')
        if environment.get('BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED')!=expected_original:
            raise ValueError(f'Несогласованная настройка сравнения с исходником: {service}')


if __name__=='__main__':
    try:
        check(json.load(sys.stdin),sys.argv[1],sys.argv[2] if len(sys.argv)>2 else 'false')
    except (ValueError,KeyError,IndexError,TypeError) as exc:
        raise SystemExit(str(exc)) from exc
