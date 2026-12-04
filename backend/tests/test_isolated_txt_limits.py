"""Check the TXT child process limits without imposing them on pytest."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="The worker resource limits are Linux-only")
def test_txt_parser_applies_linux_limits():
    parser = Path(__file__).resolve().parents[1] / "app/processing/isolated_txt.py"
    source = """
import errno
import os
import resource
import runpy
import signal
import sys
import tempfile

runpy.run_path(sys.argv[1])["apply_linux_limits"]()
assert resource.getrlimit(resource.RLIMIT_AS) == (1024**3, 1024**3)
assert resource.getrlimit(resource.RLIMIT_CPU) == (35, 40)
assert resource.getrlimit(resource.RLIMIT_NOFILE) == (64, 64)
limit = 64 * 1024 * 1024
assert resource.getrlimit(resource.RLIMIT_FSIZE) == (limit, limit)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
with tempfile.TemporaryFile() as output:
    output.seek(limit)
    try:
        os.write(output.fileno(), b"x")
    except OSError as exc:
        assert exc.errno == errno.EFBIG
    else:
        raise AssertionError("Linux did not enforce the output limit")
"""
    subprocess.run([sys.executable, "-c", source, str(parser)], check=True, timeout=5)
