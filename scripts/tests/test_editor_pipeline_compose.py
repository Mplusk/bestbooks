import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('editor_compose',Path(__file__).parents[1]/'check-editor-pipeline-compose.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ComposeEditorPipeline(unittest.TestCase):
    def test_explicit_and_consistent_across_runtime_services(self):
        flag='BOOKFACTORY_EDITOR_PIPELINE_ENABLED'
        for expected in ('true','false'):
            compose={'services':{name:{'environment':{flag:expected,'BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED':'false','BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED':'false','BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID':''}} for name in ('api','worker','scheduler')}}
            module.check(compose,expected)
            for name in compose['services']:
                original=compose['services'][name]['environment'].pop(flag)
                with self.assertRaises(ValueError): module.check(compose,expected)
                compose['services'][name]['environment'][flag]=original
            compose['services']['worker']['environment'][flag]='false' if expected=='true' else 'true'
            with self.assertRaises(ValueError): module.check(compose,expected)

    def test_original_flag_must_match_each_service(self):
        flag='BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED'
        for expected in ('true','false'):
            compose={'services':{name:{'environment':{'BOOKFACTORY_EDITOR_PIPELINE_ENABLED':'true',flag:expected,'BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED':'false','BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID':''}} for name in ('api','worker','scheduler')}}
            module.check(compose,'true',expected)
            for name in compose['services']:
                compose['services'][name]['environment'][flag]='false' if expected=='true' else 'true'
                with self.assertRaises(ValueError): module.check(compose,'true',expected)
                compose['services'][name]['environment'][flag]=expected

    def test_next_cycle_and_pilot_scope_are_consistent(self):
        project='11111111-1111-4111-8111-111111111111'
        for scope in ('',project):
            env={'BOOKFACTORY_EDITOR_PIPELINE_ENABLED':'true','BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED':'true',
                 'BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED':'true','BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID':scope}
            compose={'services':{name:{'environment':dict(env)} for name in ('api','worker','scheduler')}}
            module.check(compose,'true','true','true',scope)
            for field in ('BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED','BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID'):
                for name in compose['services']:
                    original=compose['services'][name]['environment'][field]
                    compose['services'][name]['environment'][field]='mismatch'
                    with self.assertRaises(ValueError): module.check(compose,'true','true','true',scope)
                    compose['services'][name]['environment'][field]=original
            with self.assertRaises(ValueError): module.check(compose,'false','true','true',scope)
            with self.assertRaises(ValueError): module.check(compose,'true','false','true',scope)
        with self.assertRaises(ValueError): module.check({},'true','true','true','not-a-uuid')

    def test_example_stays_disabled(self):
        root=Path(__file__).parents[2]
        self.assertIn('BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED=false',(root/'.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID=',(root/'.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED: ${BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED:-false}',(root/'compose.yaml').read_text(encoding='utf-8'))
        self.assertIn('BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID: ${BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID:-}',(root/'compose.yaml').read_text(encoding='utf-8'))
        self.assertIn('BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED=false',(root/'.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED: ${BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED:-false}',(root/'compose.yaml').read_text(encoding='utf-8'))
        self.assertIn('BOOKFACTORY_EDITOR_PIPELINE_ENABLED=false',(root/'.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_EDITOR_PIPELINE_ENABLED: ${BOOKFACTORY_EDITOR_PIPELINE_ENABLED:-false}',
                      (root/'compose.yaml').read_text(encoding='utf-8'))
