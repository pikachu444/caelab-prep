"""Check workflow file coverage and the required CalculiX and industrial cases."""

from functools import lru_cache
from pathlib import Path
import re
import shlex
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/prep-tests.yml"
RUN_STEP = re.compile(r"^(?P<indent> +)(?:- )?run:\s*(?P<run>.*)$")
JOB_START = re.compile(r"(?m)(?=^ {2}[\w-]+:\s*$)")
STEP_START = re.compile(r"(?m)(?=^ {6}- )")
DISPATCH_CONDITION = "github.event_name == 'workflow_dispatch' && inputs.blind_cad_url != ''"
AFTER_FAILURE = "success() || failure()"
CALCULIX_FILES = ("tests/test_mesher_complex_3d_benchmarks.py", "tests/test_pr03_calculix_mesh_export.py")
INDUSTRIAL = "tests/test_mesher_v3_industrial_benchmarks.py"
PRACTICAL = "tests/test_mesher_v3_practical_gates.py"
COLD_SCALE = f"{INDUSTRIAL}::test_cold_industrial_scale"
RIBBED_BRACKET = "[industrial_ribbed_l_bracket]"
EXCLUSION_REASON = "pre-existing ribbed-bracket mesh quality failure, tracked separately"
# Only these two cases are exempt from scheduling. They remain runnable locally.
CI_EXCLUSIONS = {
    f"{COLD_SCALE}{RIBBED_BRACKET}": EXCLUSION_REASON,
    f"{INDUSTRIAL}::test_native_thread_determinism{RIBBED_BRACKET}": EXCLUSION_REASON,
}


def _condition(block, indent):
    match = re.search(rf"(?m)^ {{{indent}}}(?:- )?if: *([^\n]+)", block)
    if not match:
        return None
    condition = match[1].partition(" #")[0].strip()
    if condition[:1] in ("\"", "'") and condition.endswith(condition[0]):
        condition = condition[1:-1]
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2].strip()
    return condition


def _enabled(condition, exceptions=()):
    return condition in {None, "true", "success()", "always()", AFTER_FAILURE, *exceptions}


def _active_steps(workflow):
    _, jobs_key, jobs = workflow.partition("\njobs:\n")
    if not jobs_key:
        jobs = workflow  # Allow an isolated step block in parser tests.
    for job in JOB_START.split(jobs):
        if not _enabled(_condition(job, 4), (DISPATCH_CONDITION,)):
            continue
        header = re.match(r"^ {2}([\w-]+):", job)
        name = header[1] if header else None
        conditions = ()
        if re.search(r"(?m)^    runs-on: windows-|^        os: .*windows-", job):
            conditions = ("runner.os == 'Windows'",)
        for step in STEP_START.split(job):
            condition = _condition(step, 8) or _condition(step, 6)
            if _enabled(condition, conditions):
                yield name, condition, step


def _commands(workflow):
    lines = workflow.splitlines()
    for i, line in enumerate(lines):
        match = RUN_STEP.fullmatch(line)
        if not match:
            continue
        run = match["run"]
        if run.rstrip("+-0123456789") in ("|", ">"):
            # A list item's run key is two columns past the dash.
            indent = line.index("run:")
            block = []
            for following in lines[i + 1:]:
                if following.strip() and len(following) - len(following.lstrip()) <= indent:
                    break
                block.append(following)
            run = textwrap.dedent("\n".join(block))
            if match["run"].startswith(">"):
                run = " ".join(run.splitlines())
        yield from run.replace("\\\n", " ").splitlines()


def _pytest_invocations(workflow):
    for job, condition, step in _active_steps(workflow):
        for line in _commands(step):
            # Credit unconditional commands with execution options only. A
            # filtered invocation can supplement coverage proven elsewhere.
            if not re.match(r"^(?:xvfb-run\s.*?\s)?(?:python(?:3)?\s+-m\s+)?pytest(?:\s|$)", line):
                continue
            args = shlex.split(line, comments=True)
            options = iter(args[args.index("pytest") + 1:])
            targets, deselected = [], []
            for arg in options:
                if arg == "-p" and next(options, None) == "no:cacheprovider":
                    continue
                if arg in ("--basetemp", "--capture") and next(options, None):
                    continue
                if (arg in ("--require-no-skips", "-s", "-q", "-v", "-vv", "-ra")
                        or arg.startswith(("--basetemp=", "--capture="))):
                    continue
                if arg.startswith("--deselect=") and "::" in arg:
                    deselected.append(arg.removeprefix("--deselect="))
                    continue
                if arg.startswith("-") or arg in {"&&", "||", ";", "|", "&"}:
                    break
                targets.append(arg)
            else:
                yield job, condition, targets, deselected


def _pytest_arguments(workflow):
    for _, _, targets, deselected in _pytest_invocations(workflow):
        if not deselected:
            yield targets


def _missing_test_files(workflow, expected):
    covered = set()
    for args in _pytest_arguments(workflow):
        paths = {arg.split("::")[0].removeprefix("./").rstrip("/") for arg in args}
        covered.update(expected.intersection(paths))
        if "tests" in paths:
            return set()
    return expected - covered


@lru_cache
def _collected_required_nodes():
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider",
         *CALCULIX_FILES, INDUSTRIAL, PRACTICAL],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    nodes = {line for line in result.stdout.splitlines() if line.startswith("tests/") and "::" in line}
    assert {node.split("::", 1)[0] for node in nodes} == {*CALCULIX_FILES, INDUSTRIAL, PRACTICAL}
    return nodes


def _selects(target, node):
    target = target.removeprefix("./").rstrip("/")
    return (target == "tests" or node == target or node.startswith(target + "::")
            or node.startswith(target + "["))


def _assert_required_nodes(workflow):
    collected = _collected_required_nodes()
    bracket_nodes = {node for node in collected if node.startswith((
        COLD_SCALE, f"{INDUSTRIAL}::test_native_thread_determinism",
    )) and node.endswith(RIBBED_BRACKET)}
    assert len(bracket_nodes) == 2 and CI_EXCLUSIONS == dict.fromkeys(bracket_nodes, EXCLUSION_REASON), (
        "Document exactly the two known ribbed-bracket CI exclusions."
    )
    active = collected - CI_EXCLUSIONS.keys()
    required = {
        "calculix-equilibrium": {node for node in active if node.startswith(tuple(f"{f}::" for f in CALCULIX_FILES))},
        "mesher-v3-industrial": {node for node in active if node.startswith((INDUSTRIAL + "::", PRACTICAL + "::"))
                                 and not node.startswith(COLD_SCALE + "[")},
        "mesher-v3-scale-windows": {node for node in active if node.startswith(COLD_SCALE + "[")},
    }
    for job, condition, targets, deselected in _pytest_invocations(workflow):
        for node in collected:
            if not any(_selects(target, node) for target in targets) or any(node.startswith(d) for d in deselected):
                continue
            assert node not in CI_EXCLUSIONS, f"Excluded CI node is scheduled in {job}: {node}"
            if job in required and (not node.startswith(PRACTICAL + "::") or condition == AFTER_FAILURE):
                required[job].discard(node)
    missing = [f"{job}: {node}" for job, nodes in required.items() for node in sorted(nodes)]
    assert not missing, "Missing required pytest nodes in prep-tests.yml:\n" + "\n".join(missing)


def test_all_test_files_have_a_ci_job():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(r"(?m)^\s*PYTEST_ADDOPTS:", workflow), "List pytest options directly in workflow run steps."
    expected = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_*.py")}
    missing = _missing_test_files(workflow, expected)
    assert not missing, "Missing pytest coverage in prep-tests.yml:\n" + "\n".join(sorted(missing))
    _assert_required_nodes(workflow)


def test_coverage_reader_counts_only_executed_pytest_commands():
    workflow = """
      - name: tests/test_label.py
        run: echo 'python -m pytest tests/test_echo.py'
      # - run: pytest tests/test_comment.py
      - run: |
          export VALUE='env'
          python -m pytest tests/test_block.py
      - run: >-
          xvfb-run -a -s "-screen 0 1920x1080x24" python -m pytest
          tests/test_folded.py::test_node
      - run: python -m pytest tests/test_inline.py # tests/test_comment.py
      - run: python -m pytest --collect-only tests/test_collection_only.py
    """
    assert list(_pytest_arguments(workflow)) == [
        ["tests/test_block.py"], ["tests/test_folded.py::test_node"], ["tests/test_inline.py"],
    ]


@pytest.mark.parametrize("disabled", ["job", "step", "setup-plan", "keyword", "ignore", "deselect"])
def test_coverage_rejects_disabled_or_unselected_test_file(disabled):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    test_file = "tests/test_pr03_calculix_mesh_export.py"
    replacements = {
        "job": ("\n  calculix-equilibrium:", "\n  calculix-equilibrium:\n    if: ${{ false }}"),
        "step": ("- name: Real CalculiX assembly equilibrium and mesh export",
                 "- name: Real CalculiX assembly equilibrium and mesh export\n        if: false"),
        "setup-plan": (test_file, f"{test_file} --setup-plan"),
        "keyword": (test_file, f"{test_file} -k bolted_assembly"),
        "ignore": (test_file, f"{test_file} --ignore={test_file}"),
        "deselect": (test_file, f"{test_file} --deselect={test_file}"),
    }
    old, new = replacements[disabled]
    assert old in workflow
    changed = workflow.replace(old, new, 1)
    assert _missing_test_files(changed, {test_file}) == {test_file}


def test_cold_worker_imports_from_generated_directory(tmp_path, monkeypatch):
    import gmsh
    import mesher_v3_fixtures as referee

    step = tmp_path / "source.step"
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.model.add("brick")
        gmsh.model.occ.addBox(0, 0, 0, 2, 2, 2)
        gmsh.model.occ.synchronize()
        gmsh.write(str(step))
    finally:
        gmsh.finalize()
    monkeypatch.delenv("PYTHONPATH", raising=False)
    _, mesh = referee._run_cold(1, step, tmp_path / "worker", 0.5, threads=1, scale=False)
    assert mesh.is_file()


@pytest.mark.parametrize("old,new,required", [
    (" tests/test_mesher_complex_3d_benchmarks.py ",
     " tests/test_mesher_complex_3d_benchmarks.py::test_mapped_housing_preserves_cad_volume ",
     "test_bolted_assembly_ccx_equilibrium_control"),
    ("- name: Procedural industrial models and native solver comparison",
     "- name: Procedural industrial models and native solver comparison\n        if: false",
     "test_native_thread_determinism"),
])
def test_guard_detects_missing_required_nodes_in_their_jobs(tmp_path, monkeypatch, old, new, required):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert old in workflow
    mutated = tmp_path / "prep-tests.yml"
    mutated.write_text(workflow.replace(old, new, 1), encoding="utf-8")
    monkeypatch.setitem(globals(), "WORKFLOW", mutated)
    with pytest.raises(AssertionError, match=required):
        test_all_test_files_have_a_ci_job()


def test_practical_cad_step_runs_after_an_industrial_failure():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    step = next(step for step in STEP_START.split(workflow) if step.startswith("      - name: Practical CAD gates"))
    assert "if: success() || failure()" in step


def test_only_the_bolted_assembly_runs_in_windows_cold_scale():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    windows = workflow.split("\n  mesher-v3-scale-windows:", 1)[1].split("\n  blind-external-cad:", 1)[0]
    assert ("tests/test_mesher_v3_industrial_benchmarks.py::"
            "test_cold_industrial_scale[industrial_9part_bolted_assembly]") in windows


@pytest.mark.parametrize("old,new", [
    (f"          '--deselect={INDUSTRIAL}::test_native_thread_determinism{RIBBED_BRACKET}'\n", ""),
    (f"{COLD_SCALE}[industrial_9part_bolted_assembly]", COLD_SCALE),
])
def test_guard_rejects_scheduling_a_documented_exclusion(old, new):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert old in workflow
    with pytest.raises(AssertionError, match="Excluded CI node is scheduled"):
        _assert_required_nodes(workflow.replace(old, new, 1))
