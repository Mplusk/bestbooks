"""Check the editor switch without displaying the rest of the environment."""
import json
import sys
from uuid import UUID


def check(compose, expected, expected_original='false', expected_next='false', expected_project=''):
    if any(value not in {'true','false'} for value in (expected,expected_original,expected_next)):
        raise ValueError('Ожидалось true или false')
    if expected_next=='true' and (expected!='true' or expected_original!='true'):
        raise ValueError('Второй цикл требует редакторский конвейер и сравнение с исходником')
    if expected_project:
        try: canonical=str(UUID(expected_project))==expected_project
        except (ValueError,TypeError,AttributeError): canonical=False
        if not canonical: raise ValueError('Некорректный UUID проекта второго цикла')
    for service in ('api','worker','scheduler'):
        environment=compose.get('services',{}).get(service,{}).get('environment',{})
        if not isinstance(environment,dict) or environment.get('BOOKFACTORY_EDITOR_PIPELINE_ENABLED')!=expected:
            raise ValueError(f'Несогласованная настройка редакторского конвейера: {service}')
        if environment.get('BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED')!=expected_original:
            raise ValueError(f'Несогласованная настройка сравнения с исходником: {service}')
        if environment.get('BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED')!=expected_next:
            raise ValueError(f'Несогласованная настройка второго цикла: {service}')
        if environment.get('BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID')!=expected_project:
            raise ValueError(f'Несогласованная область второго цикла: {service}')


if __name__=='__main__':
    try:
        check(json.load(sys.stdin),sys.argv[1],sys.argv[2] if len(sys.argv)>2 else 'false',
              sys.argv[3] if len(sys.argv)>3 else 'false',sys.argv[4] if len(sys.argv)>4 else '')
    except (ValueError,KeyError,IndexError,TypeError) as exc:
        raise SystemExit(str(exc)) from exc
