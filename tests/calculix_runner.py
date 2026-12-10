"""Launch the installed CalculiX solver in the test's working directory."""

import os
import shutil
import subprocess

import pytest


def ccx_command(directory, job, *, required=True):
    executable = shutil.which("ccx")
    if executable:
        return [executable, "-i", job]
    if os.name == "nt" and shutil.which("wsl"):
        wsl = ["wsl", "-d", "Ubuntu"]
        installed = subprocess.run([*wsl, "-e", "which", "ccx"], capture_output=True, timeout=30)
        if installed.returncode == 0:
            path = subprocess.check_output(
                [*wsl, "-e", "wslpath", "-a", directory.as_posix()], text=True, timeout=30,
            ).strip()
            return [*wsl, "--cd", path, "-e", "env", "OMP_NUM_THREADS=1", "ccx", "-i", job]
    if required:
        pytest.fail("CalculiX executable unavailable")
    pytest.skip("CalculiX executable unavailable")
