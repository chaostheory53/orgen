import subprocess
import sys

import orgen


def test_version():
    assert orgen.__version__ == "0.1.0"


def test_console_script_help():
    out = subprocess.run([sys.executable, "-m", "orgen.cli", "--help"], capture_output=True, text=True)
    assert out.returncode == 0 and "orgen" in out.stdout
