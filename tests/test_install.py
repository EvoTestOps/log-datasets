import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def run(*command, cwd):
    return subprocess.run([str(c) for c in command], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


class InstallTest(unittest.TestCase):
    def test_wheel_works_in_an_empty_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            run("uv", "build", "--wheel", "-o", temp, REPO, cwd=temp)
            wheel, = temp.glob("*.whl")
            run("uv", "venv", temp / "env", cwd=temp)
            scripts = temp / "env" / ("Scripts" if os.name == "nt" else "bin")
            run("uv", "pip", "install", "--python", scripts / "python", wheel, cwd=temp)
            self.assertIn("hdfs", run(scripts / "log-dataset-downloader", "--list", cwd=temp))
            self.assertNotIn("polars", run("uv", "pip", "list", "--python", scripts / "python",
                                           cwd=temp).lower())


if __name__ == "__main__":
    unittest.main()
