import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('reuse_compose', Path(__file__).parents[1] / 'check-review-reuse-compose.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ComposeReviewReuse(unittest.TestCase):
    def test_requires_matching_explicit_values_for_every_runtime(self):
        for expected in ('true', 'false'):
            environment = {'BOOKFACTORY_REVIEW_REUSE_ENABLED': expected,'BOOKFACTORY_REVIEW_REUSE_CHAIN_ENABLED':'false'}
            compose = {'services': {name: {'environment': dict(environment)} for name in ('api', 'worker', 'scheduler')}}
            module.check(compose, expected)
            for name in compose['services']:
                for key in ('BOOKFACTORY_REVIEW_REUSE_ENABLED','BOOKFACTORY_REVIEW_REUSE_CHAIN_ENABLED'):
                    original = compose['services'][name]['environment'].pop(key)
                    with self.assertRaises(ValueError):
                        module.check(compose, expected)
                    compose['services'][name]['environment'][key] = original
            compose['services']['worker']['environment']['BOOKFACTORY_REVIEW_REUSE_ENABLED'] = 'true' if expected == 'false' else 'false'
            with self.assertRaises(ValueError):
                module.check(compose, expected)


if __name__ == '__main__':
    unittest.main()
