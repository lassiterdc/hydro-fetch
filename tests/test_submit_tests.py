"""The command that submits the suite of a commit, checked on a made-up checkout with stand-ins for uv and sbatch."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PASSING = """
import shutil

def test_one():
    assert shutil.which("uv").endswith("/work/bin/uv")
"""
FAILING = "def test_one(): assert False\n"
XDIST = '[[package]]\nname = "pytest-xdist"\n'
LOCK = 'version = 1\n\n[options]\nexclude-newer-span = "P3D"\n\n' + XDIST
MACHINE = "outputs_root: {root}\nslurm:\n  account: made-up-account\n  partition: made-up-partition\n"

# `uv run ... python ARGS` starts the Python of this test. `uv sync` writes an environment
# whose Python is that one too, with the package of the project on its path. A lock
# file without pytest-xdist gives an environment in which neither it nor pytest-timeout
# can be imported.
UV = """
import os, shlex, sys
from pathlib import Path

log = Path({log!r})
command = sys.argv[1]
with (log / f"uv-{{command}}").open("a") as calls:
    calls.write(os.environ.get("UV_EXCLUDE_NEWER", "none") + "\\n")
if (log / f"fail-{{command}}").exists():
    sys.exit(f"stand-in uv: {{command}} fails")
if command == "run":
    os.execv(sys.executable, [sys.executable, *sys.argv[sys.argv.index("python") + 1 :]])
project = Path(sys.argv[sys.argv.index("--project") + 1])
python = project / ".venv" / "bin" / "python"
python.parent.mkdir(parents=True)
source = shlex.quote(str(project / "src"))
settings = f"PYTHONPATH={{source}}"
if 'name = "pytest-xdist"' not in (project / "uv.lock").read_text():
    hidden = project / ".venv" / "hidden"
    for plugin in ("xdist", "pytest_timeout"):
        (hidden / plugin).mkdir(parents=True)
        (hidden / plugin / "__init__.py").write_text("raise ImportError('not in the lock file')")
    settings = f"PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH={{shlex.quote(str(hidden))}}:{{source}}"
python.write_text(f'#!/bin/sh\\n{{settings}} exec {{shlex.quote(sys.executable)}} "$@"\\n')
python.chmod(0o755)
"""

SBATCH = """#!/bin/sh
[ ! -e {log}/fail-sbatch ] || {{ echo "stand-in sbatch: refused" >&2; exit 1; }}
call=$(mktemp -d {log}/sbatch-XXXXXX)
printf '%s\\0' "$@" >"$call/arguments"
env -0 >"$call/environment"
cat >"$call/job"
echo 4242
"""


class Job:
    """What one call of the stand-in sbatch received, and the run folder it names."""

    def __init__(self, call: Path) -> None:
        self.arguments = (call / "arguments").read_text().split("\0")[:-1]
        entries = (call / "environment").read_text().split("\0")[:-1]
        self.environment = dict(entry.split("=", 1) for entry in entries)
        self.text = call / "job"
        self.folder = Path(self.option("chdir"))

    def option(self, name: str) -> str:
        (value,) = (a.partition("=")[2] for a in self.arguments if a.startswith(f"--{name}="))
        return value

    def files(self) -> list[str]:
        return sorted(path.name for path in self.folder.iterdir())

    def record(self) -> dict[str, str]:
        report = ElementTree.parse(self.folder / "record.xml")
        return {p.get("name", ""): p.get("value", "") for p in report.iter("property")}


class Cluster:
    """A small repository with the command, a machine file for it, and the stand-ins."""

    def __init__(self, folder: Path) -> None:
        self.root = folder / "checkout"
        self.outputs = folder / "outputs"
        self.log = folder / "log"
        self.temporary = folder / "temporary"
        self.projects = folder / "projects"
        self.machine = self.projects / "machines" / "made-up.yaml"
        bin_folder = folder / "bin"
        for made in (self.outputs, self.log, self.temporary, self.machine.parent, bin_folder):
            made.mkdir(parents=True)
        self.write_machine(MACHINE.format(root=self.outputs))

        (folder / "uv.py").write_text(UV.format(log=str(self.log)))
        uv = f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(folder / "uv.py"))} "$@"\n'
        for name, text in {"uv": uv, "sbatch": SBATCH.format(log=shlex.quote(str(self.log)))}.items():
            (bin_folder / name).write_text(text)
            (bin_folder / name).chmod(0o755)
        self.environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.environment |= {
            "PATH": f"{bin_folder}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(self.temporary),
            "HYDRO_FETCH_PROJECTS": str(self.projects),
            "HYDRO_FETCH_MACHINE": self.machine.stem,
        }

        for part in ("src/hydro_fetch", "tests", "scripts"):
            (self.root / part).mkdir(parents=True)
        (self.root / "src" / "hydro_fetch" / "__init__.py").touch()
        (self.root / "tests" / "__init__.py").touch()
        for name in ("pyproject.toml", ".gitignore", "tests/conftest.py", "scripts/submit_tests"):
            shutil.copy(ROOT / name, self.root / name)
        (self.root / "uv.lock").write_text(LOCK)
        self.write_suite(PASSING)
        self.git("init", "--quiet")
        self.commit()

    def write_machine(self, text: str) -> None:
        self.machine.write_text(text)

    def write_suite(self, text: str) -> None:
        (self.root / "tests" / "test_a.py").write_text(text)

    def git(self, *args: str, root: Path | None = None) -> str:
        identity = ["-c", "user.name=a", "-c", "user.email=a@example.org", "-c", "commit.gpgsign=false"]
        done = subprocess.run(
            ["git", *identity, *args],
            cwd=root or self.root,
            env=self.environment,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def commit(self) -> str:
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message=a")
        return self.git("rev-parse", "HEAD")

    def submit(self, *args: str, **environment: str) -> subprocess.CompletedProcess[str]:
        command = [str(self.root / "scripts" / "submit_tests"), *args]
        env = self.environment | environment
        return subprocess.run(command, cwd=self.root, env=env, capture_output=True, text=True, timeout=60)

    def submitted(self, *args: str, **environment: str) -> Job:
        """Submit, expect success, and give what sbatch received."""
        before = set(self.log.glob("sbatch-*"))
        done = self.submit(*args, **environment)
        assert done.returncode == 0, done.stderr
        (call,) = set(self.log.glob("sbatch-*")) - before
        job = Job(call)
        assert done.stdout.startswith("job 4242 tests ")
        assert done.stdout.endswith(f" in {job.folder}\n")
        return job

    def run(self, job: Job, **environment: str) -> int:
        """Run the job text as the cluster would: in the run folder, with its output in the named file."""
        env = {key: value for key, value in self.environment.items() if key != "SLURM_CPUS_PER_TASK"}
        with open(job.option("output"), "w") as output:
            done = subprocess.run(
                ["bash", str(job.text)],
                cwd=job.folder,
                env=env | environment,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=60,
            )
        assert not list(self.temporary.iterdir())
        return done.returncode

    def refused(self, *args: str, **environment: str) -> str:
        """Submit, expect a refusal that leaves nothing behind, and give its message."""
        done = self.submit(*args, **environment)
        assert done.returncode != 0, done.stdout
        assert not list(self.log.glob("sbatch-*"))
        assert not list(self.outputs.iterdir())
        return done.stderr


@pytest.fixture
def cluster(tmp_path: Path) -> Cluster:
    return Cluster(tmp_path)


@pytest.mark.parametrize(("suite", "status", "verdict"), [(PASSING, 0, "pass"), (FAILING, 1, "fail")])
def test_the_job_leaves_the_record_and_the_output(cluster: Cluster, suite: str, status: int, verdict: str) -> None:
    if suite != PASSING:
        cluster.write_suite(suite)
        cluster.commit()
    commit = cluster.git("rev-parse", "HEAD")
    job = cluster.submitted()
    assert {"--export=NIL", "--no-requeue"} <= set(job.arguments)
    assert cluster.run(job) == status
    assert job.files() == ["output.txt", "record.xml"]
    record = job.record()
    assert (record["commit"], record["verdict"], record["whole"]) == (commit, verdict, "yes")
    assert f"verdict: {verdict}" in (job.folder / "output.txt").read_text()


@pytest.mark.parametrize("name", ["tests/test_a.py", "tests/test_new.py"])
def test_uncommitted_work_is_refused_by_name(cluster: Cluster, name: str) -> None:
    # A personal setting must not hide an untracked file.
    cluster.git("config", "status.showUntrackedFiles", "no")
    (cluster.root / name).write_text(PASSING + "\n")
    message = cluster.refused()
    assert "commit these changes first" in message
    assert name in message


def test_later_edits_and_commits_do_not_reach_the_job(cluster: Cluster) -> None:
    commit = cluster.git("rev-parse", "HEAD")
    job = cluster.submitted()
    cluster.write_suite(FAILING)
    cluster.commit()
    cluster.write_suite("raise RuntimeError\n")
    assert cluster.run(job) == 0
    record = job.record()
    assert (record["commit"], record["changed_files"], record["verdict"]) == (commit, "none", "pass")


def test_a_named_earlier_commit_is_tested(cluster: Cluster) -> None:
    earlier = cluster.git("rev-parse", "HEAD")
    cluster.write_suite(FAILING)
    cluster.commit()
    job = cluster.submitted(earlier)
    assert cluster.run(job) == 0
    assert job.record()["commit"] == earlier


def test_a_commit_that_does_not_exist_is_refused(cluster: Cluster) -> None:
    assert "no such commit: deadbeef" in cluster.refused("deadbeef")


def test_a_commit_without_a_lock_file_is_refused(cluster: Cluster) -> None:
    (cluster.root / "uv.lock").unlink()
    commit = cluster.commit()
    assert f"commit {commit} has no uv.lock" in cluster.refused()


@pytest.mark.parametrize(("lock", "limit"), [(LOCK, "P3D"), ("version = 1\n", "none")])
def test_uv_gets_the_limit_of_the_lock_file(cluster: Cluster, lock: str, limit: str) -> None:
    if lock != LOCK:
        (cluster.root / "uv.lock").write_text(lock)
        cluster.commit()
    job = cluster.submitted(UV_EXCLUDE_NEWER="P9D")
    assert cluster.run(job, UV_EXCLUDE_NEWER="P9D") == 0, (job.folder / "output.txt").read_text()
    assert (cluster.log / "uv-sync").read_text() == f"{limit}\n"


@pytest.mark.parametrize("comment", ["", "  # where records go"])
@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_each_way_to_write_outputs_root_is_read(cluster: Cluster, quote: str, comment: str) -> None:
    cluster.write_machine(MACHINE.format(root=f"{quote}{cluster.outputs}{quote}{comment}"))
    assert cluster.submitted().folder.parent == cluster.outputs


def test_the_session_reaches_neither_sbatch_nor_the_suite(cluster: Cluster) -> None:
    cluster.write_suite("import os\ndef test_one(): assert not {'LEAK', 'HYDRO_FETCH_PROJECTS'} & os.environ.keys()\n")
    cluster.commit()
    job = cluster.submitted(LEAK="yes")
    assert not {"LEAK", "HYDRO_FETCH_PROJECTS"} & job.environment.keys()
    assert cluster.run(job, LEAK="yes") == 0, (job.folder / "output.txt").read_text()


def test_git_dir_of_another_repository_is_ignored(cluster: Cluster, tmp_path: Path) -> None:
    commit = cluster.git("rev-parse", "HEAD")
    other = tmp_path / "other"
    other.mkdir()
    cluster.git("init", "--quiet", root=other)
    cluster.git("commit", "--quiet", "--allow-empty", "--message=other", root=other)
    job = cluster.submitted(GIT_DIR=str(other / ".git"))
    assert cluster.run(job) == 0
    assert job.record()["commit"] == commit


def test_two_submissions_of_one_commit_stay_apart(cluster: Cluster) -> None:
    first, second = cluster.submitted(), cluster.submitted()
    assert first.folder != second.folder

    def contents() -> dict[Path, int]:
        return {path: path.lstat().st_mtime_ns for path in second.folder.rglob("*")}

    before = contents()
    assert cluster.run(first) == 0
    assert contents() == before
    assert cluster.run(second) == 0


@pytest.mark.parametrize("step", ["run", "sbatch"])
def test_a_failed_step_leaves_no_run_folder(cluster: Cluster, step: str) -> None:
    (cluster.log / f"fail-{step}").touch()
    assert "stand-in" in cluster.refused()


@pytest.mark.parametrize(
    ("step", "cause"), [("copy", "code could not be copied"), ("sync", "libraries could not be installed")]
)
def test_a_job_that_cannot_install_fails_and_leaves_only_the_output(cluster: Cluster, step: str, cause: str) -> None:
    job = cluster.submitted()
    if step == "copy":
        shutil.rmtree(job.folder / "work" / "code")
    else:
        (cluster.log / "fail-sync").touch()
    assert cluster.run(job) == 1
    assert job.files() == ["output.txt"]
    assert cause in (job.folder / "output.txt").read_text()


def test_the_tested_code_lies_on_the_node_not_in_the_run_folder(cluster: Cluster) -> None:
    seen = cluster.log / "tested"
    cluster.write_suite(
        "from pathlib import Path\nimport hydro_fetch\n"
        f"def test_one(): Path({str(seen)!r}).write_text(f'{{__file__}}\\n{{hydro_fetch.__file__}}')\n"
    )
    cluster.commit()
    job = cluster.submitted()
    assert cluster.run(job) == 0, (job.folder / "output.txt").read_text()
    for path in seen.read_text().splitlines():
        assert Path(path).is_relative_to(cluster.temporary)


BAD_MACHINES = {
    "without slurm": ("outputs_root: {root}\n", "has no slurm entry"),
    "without outputs_root": ("slurm:\n  account: a\n  partition: p\n", "write outputs_root of"),
    "outputs_root absent": ("outputs_root: {root}/absent\n", "is no folder"),
    "outputs_root a file": ("outputs_root: {file}\n", "is no folder"),
    "outputs_root in a block": ("outputs_root: >-\n  {root}\n", "on one line"),
}


@pytest.mark.parametrize("case", BAD_MACHINES)
def test_a_machine_file_that_cannot_serve_is_refused(cluster: Cluster, case: str) -> None:
    text, cause = BAD_MACHINES[case]
    cluster.write_machine(text.format(root=cluster.outputs, file=cluster.machine))
    assert cause in cluster.refused()


@pytest.mark.parametrize(("machine", "cause"), [("", "HYDRO_FETCH_MACHINE: is not set"), ("nowhere", "nowhere.yaml")])
def test_a_machine_that_is_not_named_or_has_no_file_is_refused(cluster: Cluster, machine: str, cause: str) -> None:
    assert cause in cluster.refused(HYDRO_FETCH_MACHINE=machine)


@pytest.mark.parametrize(
    ("args", "purpose"),
    [(["--purpose", """it's a "trial" of $HOME; twice"""], """it's a "trial" of $HOME; twice"""), ([], "not stated")],
)
def test_the_record_states_the_purpose(cluster: Cluster, args: list[str], purpose: str) -> None:
    job = cluster.submitted(*args)
    assert cluster.run(job) == 0
    assert job.record()["purpose"] == purpose


def test_sbatch_receives_what_the_machine_file_states(cluster: Cluster) -> None:
    job = cluster.submitted()
    assert job.option("account") == "made-up-account"
    assert job.option("partition") == "made-up-partition"
    assert job.folder.parent == cluster.outputs
    assert Path(job.option("output")) == job.folder / "output.txt"


def test_sbatch_is_asked_for_the_cores_of_the_test_processes(cluster: Cluster) -> None:
    job = cluster.submitted()
    assert (job.option("cpus-per-task"), job.option("mem")) == ("8", "16G")


@pytest.mark.parametrize(("lock", "processes"), [(LOCK, "-n 2 "), (LOCK.replace(XDIST, ""), "")])
def test_the_job_uses_its_cores_only_with_xdist_in_the_lock_file(cluster: Cluster, lock: str, processes: str) -> None:
    if lock != LOCK:
        (cluster.root / "uv.lock").write_text(lock)
        cluster.commit()
    job = cluster.submitted()
    # Slurm sets this in the job, to the number that sbatch was asked for.
    assert cluster.run(job, SLURM_CPUS_PER_TASK="2") == 0, (job.folder / "output.txt").read_text()
    record = job.record()
    assert record["verdict"] == "pass"
    assert record["arguments"].startswith("-n 2 " if processes else "--junitxml")
    assert ("--timeout=900" in record["arguments"]) == bool(processes)
