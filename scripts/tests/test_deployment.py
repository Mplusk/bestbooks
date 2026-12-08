import hashlib
import importlib.util
import re
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

spec = importlib.util.spec_from_file_location("deployment", Path(__file__).parents[1] / "check-deployment.py")
deployment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployment)


def response(version):
    body = BytesIO(b'{"status":"ok"}')
    body.headers = {"X-Release": hashlib.sha256(version.encode()).hexdigest()}
    return body


class Check(unittest.TestCase):
    @patch.object(deployment.time, "sleep")
    def test_waits_for_matching_release_and_private_route(self, sleep):
        denied = HTTPError("url", 401, "", {}, None)
        maintenance = HTTPError("url", 503, "", {"X-Release-Stage": "/phase-start"}, None)
        with patch.object(deployment, "urlopen", side_effect=[maintenance, response("old"), response("new"), denied]):
            deployment.check("new")
        self.assertEqual(sleep.call_count, 2)

    def test_anonymous_success_fails(self):
        with patch.object(deployment, "urlopen", side_effect=[response("new"), response("new")]):
            with self.assertRaises(RuntimeError):
                deployment.check("new")

    def test_deadline_is_bounded_and_fast_path_stays_immediate(self):
        with patch.object(deployment, 'urlopen') as request:
            with self.assertRaises(SystemExit):
                deployment.check('new', timeout=0)
            request.assert_not_called()

    def test_release_timeouts_allow_scheduler_and_worker_drain(self):
        root = Path(__file__).resolve().parents[2]
        release = (root / 'scripts/release.sh').read_text(encoding='utf-8')
        unit = (root / 'deploy/bestbooks-pull.service').read_text(encoding='utf-8')
        workflow = (root / '.github/workflows/ci.yml').read_text(encoding='utf-8')
        scheduler = int(re.search(r'docker stop --signal SIGINT --time (\d+)', release).group(1))
        worker = int(re.search(r'"\$\{compose\[@\]\}" stop -t (\d+) worker', release).group(1))
        service = int(re.search(r'^TimeoutStartSec=(\d+)$', unit, re.MULTILINE).group(1))
        job = int(re.search(r'  verify-production:.*?    timeout-minutes: (\d+)', workflow, re.DOTALL).group(1)) * 60
        self.assertEqual(scheduler, 2100)
        self.assertEqual(worker, 1800)
        self.assertGreaterEqual(service, scheduler + 300)
        self.assertGreaterEqual(deployment.VERIFY_TIMEOUT_SECONDS, scheduler + 300)
        self.assertGreaterEqual(job, deployment.VERIFY_TIMEOUT_SECONDS + 120)


if __name__ == "__main__":
    unittest.main()
