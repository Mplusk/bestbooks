"""Writer proof opt-in is shared and defaults to disabled; no provider calls."""
import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(('value','expected'),[(None,'False False'),('false','False False'),('true','True True')])
def test_writer_pipeline_opt_in_is_consistent(value,expected):
    environment=os.environ.copy()
    environment['DATABASE_URL']='sqlite://'
    environment['BOOKFACTORY_BLOCK_GOOGLE_API']='true'
    if value is None:
        environment.pop('BOOKFACTORY_SCENE_WRITER_PIPELINE_ENABLED',None)
    else:
        environment['BOOKFACTORY_SCENE_WRITER_PIPELINE_ENABLED']=value
    result=subprocess.run([sys.executable,'-c',
        'from bookfactory import scene_stage_evidence as s, scene_writer_provenance as w; print(s.ENABLED,w.ENABLED)'],
        env=environment,capture_output=True,text=True,timeout=30,check=True)
    assert result.stdout.strip()==expected


@pytest.mark.parametrize(('value','expected'),[(None,'False'),('false','False'),('true','True')])
def test_specialist_pipeline_defaults_to_off(value,expected):
    environment=os.environ.copy()
    environment['DATABASE_URL']='sqlite://'
    environment['BOOKFACTORY_BLOCK_GOOGLE_API']='true'
    if value is None: environment.pop('BOOKFACTORY_SCENE_SPECIALIST_PIPELINE_ENABLED',None)
    else: environment['BOOKFACTORY_SCENE_SPECIALIST_PIPELINE_ENABLED']=value
    result=subprocess.run([sys.executable,'-c',
        'from bookfactory import scene_specialist_provenance as s; print(s.ENABLED)'],
        env=environment,capture_output=True,text=True,timeout=30,check=True)
    assert result.stdout.strip()==expected
