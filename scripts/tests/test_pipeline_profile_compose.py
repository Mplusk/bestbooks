import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1]
PROFILE = runpy.run_path(str(SCRIPTS / "check-pipeline-profile-compose.py"))


class ComposePipelineProfile(unittest.TestCase):
    base = "BOOKFACTORY_BLOCK_GOOGLE_API=true\nBOOKFACTORY_SCENE_RESUME_ENABLED=true\n"

    def test_profile_preserves_the_exact_pilot_scope(self):
        project = "11111111-1111-4111-8111-111111111111"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pipeline.env"
            for scope in (project, ""):
                path.write_text(
                    self.base + "BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED=true\n"
                    + f"BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID={scope}\n",
                    encoding="utf-8",
                )
                flags = PROFILE["profile"](path)
                self.assertEqual(flags["BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED"], "true")
                self.assertEqual(flags[PROFILE["NEXT_CYCLE_PROJECT"]], scope)

    def test_profile_rejects_invalid_scope_and_non_boolean_flags(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pipeline.env"
            for line in ("BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID=anything",
                         "BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED=anything"):
                path.write_text(self.base + line + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Invalid production pipeline flag"):
                    PROFILE["profile"](path)


if __name__ == "__main__":
    unittest.main()
