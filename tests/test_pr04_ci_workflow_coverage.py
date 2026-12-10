"""Every test module must be reachable from the Prep test workflow."""

from pathlib import Path
import re
import shlex
import textwrap


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/prep-tests.yml"
RUN_STEP = re.compile(r"^(?P<indent> +)(?:- )?run:\s*(?P<run>.*)$")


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
    for line in _commands(workflow):
        # Only count direct invocations in run steps, including the Xvfb wrapper.
        if not re.match(r"^\s*(?:xvfb-run\s.*?\s)?(?:python(?:3)?\s+-m\s+)?pytest(?:\s|$)", line):
            continue
        args = shlex.split(line, comments=True)
        args = args[args.index("pytest") + 1:]
        if not {"--collect-only", "--collectonly", "--co", "--setup-only"}.intersection(args):
            yield args


def test_all_test_files_have_a_ci_job():
    args_by_invocation = list(_pytest_arguments(WORKFLOW.read_text(encoding="utf-8")))
    expected = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_*.py")}
    covered = set()
    for args in args_by_invocation:
        paths = {arg.split("::")[0].removeprefix("./").rstrip("/") for arg in args}
        covered.update(expected.intersection(paths))
        if "tests" in paths and not any(
            arg.startswith(("-k", "-m", "--ignore", "--deselect")) for arg in args
        ):
            covered.update(expected)
    assert not expected - covered, "Missing pytest coverage in prep-tests.yml:\n" + "\n".join(sorted(expected - covered))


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
