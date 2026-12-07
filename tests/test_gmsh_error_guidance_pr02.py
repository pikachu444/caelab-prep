import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from caelab_prep.adapters.gmsh_backend import DependencyError, GmshBackend, GmshBackendError
from caelab_prep.application.mesher_v3 import generate_mesh_v3
from caelab_prep.cae_core.errors import PrepError


_MISSING = """raise ModuleNotFoundError("No module named 'gmsh'", name="gmsh")"""
_MISSING_DIAGNOSTIC = "No module named 'gmsh'"
_LOAD_FAILURE = "libgmsh: required runtime library could not be found"
_INITIALIZE_FAILURE = "Native SDK rejected its startup configuration"


@pytest.fixture
def stub_gmsh(tmp_path, monkeypatch):
    original = sys.modules.get("gmsh")

    def install(source):
        # Shadow the SDK in the CLI and its worker, as well as the in-process V3 path.
        (tmp_path / "gmsh.py").write_text(source, encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.delitem(sys.modules, "gmsh", raising=False)
        monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)

    yield install
    if original is None:
        sys.modules.pop("gmsh", None)


@pytest.fixture
def step(tmp_path):
    source = tmp_path / "part.step"
    source.touch()  # Startup errors occur before the CAD reader opens the source.
    return source


def _initialization_failure(exception):
    return (
        "__version__ = '4.15.2'\n"
        "libpath = 'libgmsh'\n"
        "def initialize(*args, **kwargs):\n"
        f"    raise {exception}({_INITIALIZE_FAILURE!r})\n"
    )


def _assert_install_guidance(message):
    assert "Gmsh Python package is missing" in message
    assert 'python -m pip install -e ".[cad]"' in message
    assert 'python -m pip install "gmsh==4.15.2"' in message


def _assert_runtime_guidance(message, problem, diagnostic):
    assert problem in message
    assert "runtime dependencies" in message
    assert diagnostic in message
    assert "pip install" not in message
    assert "package is missing" not in message


@pytest.mark.parametrize("inspect", [False, True], ids=["mesh", "geometry-inspection"])
def test_backend_preserves_missing_package_guidance_from_worker(stub_gmsh, step, tmp_path, inspect):
    stub_gmsh(_MISSING)
    backend = GmshBackend()
    with pytest.raises(DependencyError) as caught:
        if inspect:
            backend.inspect_geometry(step, tmp_path / "output")
        else:
            backend.generate(step, tmp_path / "output", 2)

    error = caught.value.to_dict()
    assert error["code"] == "dependency_error"
    assert error["details"]["returncode"] == 1
    assert error["details"]["worker_details"]["diagnostic"] == _MISSING_DIAGNOSTIC
    _assert_install_guidance(error["message"])


@pytest.mark.parametrize(("stub", "code", "problem", "diagnostic"), [
    (f"raise OSError({_LOAD_FAILURE!r})", "dependency_error", "shared library could not be loaded", _LOAD_FAILURE),
    ("libpath = None", "dependency_error", "shared library was not found", ""),
    (_initialization_failure("OSError"), "dependency_error", "initialization failed", _INITIALIZE_FAILURE),
    (_initialization_failure("RuntimeError"), "sdk_error", "initialization failed", _INITIALIZE_FAILURE),
])
def test_backend_keeps_native_startup_errors_distinct(stub_gmsh, step, tmp_path, stub, code, problem, diagnostic):
    stub_gmsh(stub)
    with pytest.raises(GmshBackendError) as caught:
        GmshBackend().generate(step, tmp_path / "output", 2)

    error = caught.value
    assert error.code == code
    assert isinstance(error, DependencyError) == (code == "dependency_error")
    assert error.details["returncode"] == 1
    if diagnostic:
        assert error.details["worker_details"]["diagnostic"] == diagnostic
    _assert_runtime_guidance(str(error), problem, diagnostic)


def test_backend_preserves_transitive_import_failure(stub_gmsh, step, tmp_path):
    diagnostic = "No module named 'test_gmsh_binding_dependency'"
    stub_gmsh(f"raise ModuleNotFoundError({diagnostic!r}, name='test_gmsh_binding_dependency')")
    with pytest.raises(DependencyError) as caught:
        GmshBackend().generate(step, tmp_path / "output", 2)

    assert caught.value.code == "dependency_error"
    assert diagnostic in str(caught.value)
    assert "pip install" not in str(caught.value)


def test_v3_exposes_install_guidance_in_prep_error(stub_gmsh, step, tmp_path):
    stub_gmsh(_MISSING)
    with pytest.raises(PrepError) as caught:
        generate_mesh_v3(step, tmp_path / "output", 2)

    assert caught.value.code == "dependency_error"
    assert caught.value.details["diagnostic"] == _MISSING_DIAGNOSTIC
    _assert_install_guidance(caught.value.message)


@pytest.mark.parametrize(("stub", "code", "problem", "diagnostic"), [
    (f"raise OSError({_LOAD_FAILURE!r})", "dependency_error", "shared library could not be loaded", _LOAD_FAILURE),
    ("def isInitialized(): return False\n" + _initialization_failure("RuntimeError"),
     "sdk_error", "initialization failed", _INITIALIZE_FAILURE),
])
def test_v3_exposes_runtime_guidance_in_prep_error(stub_gmsh, step, tmp_path, stub, code, problem, diagnostic):
    stub_gmsh(stub)
    with pytest.raises(PrepError) as caught:
        generate_mesh_v3(step, tmp_path / "output", 2)

    assert caught.value.code == code
    assert caught.value.details["diagnostic"] == diagnostic
    _assert_runtime_guidance(caught.value.message, problem, diagnostic)


def _cli(*args):
    return subprocess.run([sys.executable, "-m", "caelab_prep", *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8")


@pytest.mark.parametrize("stub", [_MISSING, f"raise OSError({_LOAD_FAILURE!r})"], ids=["missing", "native-load"])
def test_cli_mesh_reports_startup_errors_as_json(stub_gmsh, step, tmp_path, stub):
    stub_gmsh(stub)
    result = _cli("mesh", step, "--output", tmp_path / "output", "--size", 2)

    assert result.returncode == 1
    assert result.stderr == ""
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "dependency_error"
    if stub == _MISSING:
        _assert_install_guidance(error["message"])
    else:
        _assert_runtime_guidance(error["message"], "shared library could not be loaded", _LOAD_FAILURE)


def test_cli_inspect_reads_rad_with_gmsh_blocked(stub_gmsh):
    stub_gmsh(_MISSING)
    source = Path(__file__).resolve().parents[1] / "examples/rad/shell_panels_0000.rad"
    result = _cli("inspect", source)

    assert result.returncode == 0, result.stdout
    assert result.stderr == ""
    assert json.loads(result.stdout)["document_id"]


@pytest.mark.parametrize(
    ("stub", "code", "problem", "diagnostic"),
    [
        (_MISSING, "dependency_error", None, _MISSING_DIAGNOSTIC),
        (f"raise OSError({_LOAD_FAILURE!r})", "dependency_error", "shared library could not be loaded", _LOAD_FAILURE),
        (_initialization_failure("OSError"), "dependency_error", "initialization failed", _INITIALIZE_FAILURE),
        (_initialization_failure("Exception"), "sdk_error", "initialization failed", _INITIALIZE_FAILURE),
    ],
    ids=["missing", "native-load", "init-oserror", "init-exception"],
)
def test_structured_mesh_worker_reports_startup_errors_with_guidance(stub_gmsh, tmp_path, stub, code, problem, diagnostic):
    stub_gmsh(stub)
    recipe = {
        "mode": "hex",
        "unit": "cm",
        "corners": [[0, 0, 0], [4, 0, 0], [3, 2, 0], [0.5, 2, 0]],
        "divisions": [4, 2],
        "vector": [0.5, 0.2, 2],
        "layers": 2,
        "name": "User sweep",
    }
    recipe_path = tmp_path / "recipe.json"
    recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
    out_dir = tmp_path / "structured_out"
    result = subprocess.run(
        [sys.executable, "-m", "caelab_prep.application.structured_mesh_worker", str(recipe_path), str(out_dir)],
        capture_output=True, text=True, encoding="utf-8",
    )

    assert result.returncode == 1
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["code"] == code
    assert payload["error"]["details"]["diagnostic"] == diagnostic
    if problem is None:
        _assert_install_guidance(payload["error"]["message"])
    else:
        _assert_runtime_guidance(payload["error"]["message"], problem, diagnostic)
