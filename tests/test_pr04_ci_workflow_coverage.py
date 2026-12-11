"""Every test module must be reachable from the Prep test workflow."""

from pathlib import Path
import re
import shlex
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/prep-tests.yml"
RUN_STEP = re.compile(r"^(?P<indent> +)(?:- )?run:\s*(?P<run>.*)$")
JOB_START = re.compile(r"(?m)(?=^ {2}[\w-]+:\s*$)")
STEP_START = re.compile(r"(?m)(?=^ {6}- )")
DISPATCH_CONDITION = "github.event_name == 'workflow_dispatch' && inputs.blind_cad_url != ''"


def _enabled(block, indent, conditions=()):
    match = re.search(rf"(?m)^ {{{indent}}}(?:- )?if: *([^\n]+)", block)
    if not match:
        return True
    condition = match[1].partition(" #")[0].strip()
    if condition[:1] in ("\"", "'") and condition.endswith(condition[0]):
        condition = condition[1:-1]
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2].strip()
    return condition in {"true", "success()", "always()", *conditions}


def _active_steps(workflow):
    _, jobs_key, jobs = workflow.partition("\njobs:\n")
    if not jobs_key:
        jobs = workflow  # Allow an isolated step block in parser tests.
    for job in JOB_START.split(jobs):
        if not _enabled(job, 4, (DISPATCH_CONDITION,)):
            continue
        conditions = ()
        if re.search(r"(?m)^    runs-on: windows-|^        os: .*windows-", job):
            conditions = ("runner.os == 'Windows'",)
        for step in STEP_START.split(job):
            if _enabled(step, 6, conditions) and _enabled(step, 8, conditions):
                yield step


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


def _pytest_arguments(workflow):
    for step in _active_steps(workflow):
        for line in _commands(step):
            # Credit unconditional commands with execution options only. A
            # filtered invocation can supplement coverage proven elsewhere.
            if not re.match(r"^(?:xvfb-run\s.*?\s)?(?:python(?:3)?\s+-m\s+)?pytest(?:\s|$)", line):
                continue
            args = shlex.split(line, comments=True)
            options = iter(args[args.index("pytest") + 1:])
            targets = []
            for arg in options:
                if arg == "-p" and next(options, None) == "no:cacheprovider":
                    continue
                if arg in ("--basetemp", "--capture") and next(options, None):
                    continue
                if (arg in ("--require-no-skips", "-s", "-q", "-v", "-vv", "-ra")
                        or arg.startswith(("--basetemp=", "--capture="))):
                    continue
                if arg.startswith("-") or arg in {"&&", "||", ";", "|", "&"}:
                    break
                targets.append(arg)
            else:
                yield targets


def _missing_test_files(workflow, expected):
    covered = set()
    for args in _pytest_arguments(workflow):
        paths = {arg.split("::")[0].removeprefix("./").rstrip("/") for arg in args}
        covered.update(expected.intersection(paths))
        if "tests" in paths:
            return set()
    return expected - covered


def test_all_test_files_have_a_ci_job():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(r"(?m)^\s*PYTEST_ADDOPTS:", workflow), "List pytest options directly in workflow run steps."
    expected = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_*.py")}
    missing = _missing_test_files(workflow, expected)
    assert not missing, "Missing pytest coverage in prep-tests.yml:\n" + "\n".join(sorted(missing))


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
