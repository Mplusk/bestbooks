import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('branch_compose', Path(__file__).parents[1] / 'check-branch-pipeline-compose.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ComposeBranchPipeline(unittest.TestCase):
    def test_requires_matching_explicit_values_for_every_runtime(self):
        flag = 'BOOKFACTORY_BRANCH_PIPELINE_ENABLED'
        for expected in ('true', 'false'):
            compose = {'services': {name: {'environment': {flag: expected}} for name in ('api', 'worker', 'scheduler')}}
            module.check(compose, expected)
            for name in compose['services']:
                original = compose['services'][name]['environment'].pop(flag)
                with self.assertRaises(ValueError):
                    module.check(compose, expected)
                compose['services'][name]['environment'][flag] = original
            compose['services']['worker']['environment'][flag] = 'false' if expected == 'true' else 'true'
            with self.assertRaises(ValueError):
                module.check(compose, expected)

    def test_example_stays_disabled(self):
        root = Path(__file__).parents[2]
        self.assertIn('BOOKFACTORY_BRANCH_PIPELINE_ENABLED=false', (root / '.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn('BOOKFACTORY_BRANCH_PIPELINE_ENABLED: ${BOOKFACTORY_BRANCH_PIPELINE_ENABLED:-false}',
                      (root / 'compose.yaml').read_text(encoding='utf-8'))

    def test_branch_specialists_opt_in_is_shared_and_off_by_default(self):
        root = Path(__file__).parents[2]
        flag = 'BOOKFACTORY_BRANCH_SPECIALISTS_ENABLED'
        self.assertIn(flag + '=false', (root / '.env.example').read_text(encoding='utf-8').splitlines())
        self.assertIn(flag + ': ${' + flag + ':-false}', (root / 'compose.yaml').read_text(encoding='utf-8'))
        for expected in ('true', 'false'):
            compose = {'services': {name: {'environment': {flag: expected}} for name in ('api', 'worker', 'scheduler')}}
            module.check(compose, expected, flag)
            compose['services']['worker']['environment'][flag] = 'false' if expected == 'true' else 'true'
            with self.assertRaises(ValueError):
                module.check(compose, expected, flag)