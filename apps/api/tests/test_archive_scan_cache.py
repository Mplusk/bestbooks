"""Repeated archive snapshots must not hide a distinct sensitive key or value."""
import pytest

from bookfactory.archive_evidence import check_sensitive


def test_repeated_snapshots_still_scan_distinct_values_and_keys():
    snapshot={'scene_id':'synthetic','text':'Лиса посмотрела в окно.'}
    payload=[{'old':snapshot,'new':dict(snapshot)} for _ in range(50)]
    check_sensitive(payload)
    with pytest.raises(ValueError,match='закрытые поля'):
        check_sensitive([*payload,{'Client-Secret':snapshot}])
    with pytest.raises(ValueError,match='признаки секрета'):
        check_sensitive([*payload,{'new':{**snapshot,'text':'api_key=synthetic-fixture'}}])
