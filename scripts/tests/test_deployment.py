import hashlib
import importlib.util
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


if __name__ == "__main__":
    unittest.main()
