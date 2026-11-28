"""Build the mesh kernel as a platform shared library for wheel and editable installs."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext
from setuptools.command.bdist_wheel import bdist_wheel


class BuildKernel(build_ext):
    def get_ext_filename(self, fullname):
        module = Path(*fullname.split("."))
        name = "caelab_v3_kernel.dll" if sys.platform == "win32" else "libcaelab_v3_kernel.so"
        return str(module.with_name(name))

    def build_extension(self, ext):
        source = Path(__file__).resolve().parent / "src/caelab_prep/adapters/mesher_v3/_native"
        build = Path(self.build_temp).resolve() / "cmv3"
        out = Path(self.get_ext_fullpath(ext.name)).resolve().parent
        cmake = shutil.which("cmake")
        if not cmake and os.name == "nt":
            base = Path(os.environ["ProgramFiles"]) / "Microsoft Visual Studio/2022"
            cmake = next(base.glob("*/Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"), None)
        if not cmake:
            if self.editable_mode:
                ext.optional = True
                self.warn("Native meshing unavailable in this editable installation (CMake missing)")
                return
            raise RuntimeError("Building the CAELab mesh kernel requires CMake 3.18+")
        configure = [cmake, "-S", source, "-B", build, "-DCMAKE_BUILD_TYPE=Release"]
        if os.name == "nt" and not os.environ.get("CMAKE_GENERATOR"):
            architecture = {"win32": "Win32", "win-amd64": "x64", "win-arm64": "ARM64"}
            configure.extend(["-A", architecture[self.plat_name]])
        configured = subprocess.run(configure)
        if configured.returncode and self.editable_mode:
            # The existing GUI installer uses an editable checkout, including
            # on workstations without the native development toolchain.
            ext.optional = True
            self.warn("Native meshing unavailable in this editable installation (CMake configure failed)")
            return
        configured.check_returncode()
        subprocess.run([cmake, "--build", build, "--config", "Release", "--parallel"], check=True)
        subprocess.run([cmake, "--install", build, "--config", "Release", "--prefix", out], check=True)


class PlatformWheel(bdist_wheel):
    def get_tag(self):
        _, _, platform = super().get_tag()
        return "py3", "none", platform


setup(
    ext_modules=(
        [Extension("caelab_prep.adapters.mesher_v3.caelab_v3_kernel", sources=[])]
        if sys.platform in ("win32", "linux") else []
    ),
    cmdclass={"build_ext": BuildKernel, "bdist_wheel": PlatformWheel},
)
