import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('lqe_compose',Path(__file__).parents[1]/'check-lqe-resume-compose.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ComposeLqeResume(unittest.TestCase):
    def test_requires_matching_explicit_values_for_every_runtime(self):
        for expected in ('true','false'):
            compose={'services':{name:{'environment':{'BOOKFACTORY_LQE_RESUME_ENABLED':expected,
                                 'BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED':'false'}}
                                 for name in ('api','worker','scheduler')}}
            module.check(compose,expected)
            for name in compose['services']:
                original=compose['services'][name]['environment'].pop('BOOKFACTORY_LQE_RESUME_ENABLED')
                with self.assertRaises(ValueError): module.check(compose,expected)
                compose['services'][name]['environment']['BOOKFACTORY_LQE_RESUME_ENABLED']=original
            compose['services']['worker']['environment']['BOOKFACTORY_LQE_RESUME_ENABLED']='false' if expected=='true' else 'true'
            with self.assertRaises(ValueError): module.check(compose,expected)

    def test_autocompare_requires_explicit_same_value_in_every_service(self):
        compose={'services':{name:{'environment':{'BOOKFACTORY_LQE_RESUME_ENABLED':'false',
                         'BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED':'true'}}
                         for name in ('api','worker','scheduler')}}
        module.check(compose,'false','true')
        for name in compose['services']:
            environment=compose['services'][name]['environment']
            environment.pop('BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED')
            with self.assertRaises(ValueError): module.check(compose,'false','true')
            environment['BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED']='true'

    def test_example_stays_disabled(self):
        root=Path(__file__).parents[2]
        self.assertIn('BOOKFACTORY_LQE_RESUME_ENABLED=false', (root/'.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED=false', (root/'.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_LQE_RESUME_ENABLED: ${BOOKFACTORY_LQE_RESUME_ENABLED:-false}',
                      (root/'compose.yaml').read_text(encoding='utf-8'))


if __name__=='__main__':
    unittest.main()
