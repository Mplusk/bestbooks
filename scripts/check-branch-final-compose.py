"""Check this opt-in is consistent across the three runtime processes."""
import json
import sys

def check(compose,expected):
    if expected not in {'true','false'}: raise ValueError('Ожидалось true или false')
    for service in ('api','worker','scheduler'):
        value=compose.get('services',{}).get(service,{}).get('environment',{})
        if not isinstance(value,dict) or value.get('BOOKFACTORY_BRANCH_FINAL_DEFER_ENABLED')!=expected:
            raise ValueError(f'Несогласованная настройка итоговой проверки ветки: {service}')

if __name__=='__main__':
    try: check(json.load(sys.stdin),sys.argv[1])
    except (ValueError,TypeError,KeyError,IndexError) as exc: raise SystemExit(str(exc)) from exc
