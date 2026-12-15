"""Consume the mesher CAD backend while retaining Prep's SDK diagnostics."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from caelab_mesher.adapters.gmsh_backend import (
    BackendTimeoutError, CancelledError, DependencyError, GmshBackend as MesherBackend,
    GmshBackendError, _stop, _surface_parameters, cad_coordinate_length_unit,
)


_MISSING_SDK = (
    'The Gmsh Python package is missing. Run python -m pip install "gmsh==4.15.2" '
    'in this Python environment, or python -m pip install -e ".[cad]" from the Prep source directory. '
    'CAD meshing requires the Python package even if the Gmsh desktop application is installed.'
)
_GMSH_RUNTIME_HINT = (
    "Check that the Gmsh shared library and its runtime dependencies "
    "(.dll, .so, or .dylib) are available to this Python environment."
)


def import_gmsh_sdk():
    """Import ``gmsh`` without raising raw import errors; distinguishes missing pip package vs native load."""
    try:
        import gmsh
    except OSError as exc:
        raise DependencyError(
            "dependency_error", f"Gmsh native shared library could not be loaded. {_GMSH_RUNTIME_HINT} Details: {exc}",
            diagnostic=str(exc),
        ) from exc
    except Exception as exc:
        if isinstance(exc, ModuleNotFoundError) and exc.name == "gmsh":
            message = _MISSING_SDK
        else:
            message = f"Gmsh Python import failed: {exc}"
        raise DependencyError("dependency_error", message, diagnostic=str(exc)) from exc
    if not getattr(gmsh, "libpath", None):
        raise DependencyError(
            "dependency_error", f"Gmsh native shared library was not found. {_GMSH_RUNTIME_HINT}",
        )
    return gmsh


_import_gmsh = import_gmsh_sdk


class GmshBackend(MesherBackend):
    def _run(self, request, workdir, cancel_event):
        if request.get("source_kind") == "closed_tri_surface":
            return self._run_prep_worker(request, workdir, cancel_event)
        try:
            return super()._run(request, workdir, cancel_event)
        except GmshBackendError as error:
            missing = "No module named 'gmsh'"
            if isinstance(error, DependencyError) and str(error).endswith(": " + missing):
                raise DependencyError(error.code, _MISSING_SDK, **error.details,
                                      worker_details={"diagnostic": missing}) from error
            # The pinned worker flattens import and startup exceptions, and
            # finalization can mask a failed initialize(). Diagnose startup
            # alone in isolation. Never run a failed CAD job a second time.
            if error.code not in {"dependency_error", "sdk_error"} and not (
                error.code == "invalid_request" and "isInitialized" in str(error)
            ):
                raise
            try:
                self._run_prep_worker({"source_kind": "sdk_probe"}, workdir, cancel_event)
            except GmshBackendError as probe:
                if probe.code in {"dependency_error", "sdk_error"}:
                    raise probe from error
                if isinstance(probe, (CancelledError, BackendTimeoutError)):
                    raise
            raise

    def _run_prep_worker(self, request, workdir, cancel_event):
        stem = "probe-" if request["source_kind"] == "sdk_probe" else ""
        request_file = workdir / f"{stem}request.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        env = os.environ.copy()
        # Also support running a source checkout without globally installing it.
        package_parent = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [package_parent, env.get("PYTHONPATH", "")]))
        process = subprocess.Popen(
            [sys.executable, "-m", "caelab_prep.adapters.gmsh_worker", "--request", str(request_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            env=env, cwd=workdir,
        )
        deadline = time.monotonic() + self.timeout
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    _, stderr = _stop(process)
                    raise CancelledError("cancelled", "Meshing cancelled", pid=process.pid,
                                         returncode=process.returncode, workdir=str(workdir), stderr=stderr[-8000:])
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _, stderr = _stop(process)
                    raise BackendTimeoutError("timeout", "Gmsh worker exceeded timeout", pid=process.pid,
                                              returncode=process.returncode, workdir=str(workdir), stderr=stderr[-8000:])
                try:
                    stdout, stderr = process.communicate(timeout=min(remaining, 0.05))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            if process.poll() is None:
                _stop(process)
            raise
        (workdir / f"{stem}worker.log").write_text(stderr, encoding="utf-8")
        try:
            response = json.loads(stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise GmshBackendError("worker_protocol_error", "Gmsh worker did not return a JSON result",
                                   returncode=process.returncode, workdir=str(workdir), stderr=stderr[-8000:]) from exc
        if not response.get("ok"):
            error = response.get("error", {})
            cls = DependencyError if error.get("code") == "dependency_error" else GmshBackendError
            raise cls(error.get("code", "worker_error"), error.get("message", "Gmsh worker failed"),
                      returncode=process.returncode, workdir=str(workdir), stderr=stderr[-8000:],
                      **({"worker_details": error["details"]} if error.get("details") else {}))
        if process.returncode != 0:
            raise GmshBackendError("worker_error", "Worker exited unsuccessfully after returning data",
                                   returncode=process.returncode, workdir=str(workdir))
        result = response.get("result")
        if not isinstance(result, dict) or result.get("schema_version") != 1:
            raise GmshBackendError("worker_protocol_error", "Unsupported worker result schema")
        return result
