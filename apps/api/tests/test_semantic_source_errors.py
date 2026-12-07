"""A blocked source write must return a safe and actionable HTTP error."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from bookfactory.main import semantic_source_write_error


@pytest.mark.parametrize(('sqlstate','message','expected'),[
    ('55000','Semantic source guard active','семантической проверки'),
    ('40001','Semantic source guard busy','повторите'),
    ('23503','Semantic source guard unknown parent','принадлежность'),
])
def test_source_guard_errors_are_safe_http_409(sqlstate,message,expected):
    app=FastAPI()
    app.add_exception_handler(DBAPIError,semantic_source_write_error)
    class Original(Exception):
        def __init__(self):
            self.sqlstate=sqlstate
            self.diag=SimpleNamespace(message_primary=message)
    @app.get('/')
    def blocked(): raise DBAPIError('sensitive sql',{'secret':'value'},Original())
    with TestClient(app) as client:
        result=client.get('/')
    assert result.status_code==409 and expected in result.json()['detail']
    assert 'sensitive sql' not in result.text and 'secret' not in result.text
