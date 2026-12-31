#!/usr/bin/env python3
"""Build the cluster image of one commit as an Apptainer file, and print its digest.

    build_image.py --commit COMMIT --output DIR

The commit is cloned anew, so nothing that is not committed gets into the image. The wheel and the
recipe `container/Dockerfile` are taken from that clone, and the libraries from its `uv.lock`.
DIR receives `hydro-fetch-{version}.sif` and, beside it, `hydro-fetch-{version}.sif.sha256`.
The file appears there only when the whole build has passed.

It needs `git`, `uv` and Docker. Apptainer runs inside its own image.

Status 0 means the image was built. 1 means it was not.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECIPE = "container/Dockerfile"
APPTAINER = "ghcr.io/apptainer/apptainer:1.6.1@sha256:c78713bc1b4a8b09b2b3278238975591cb939ed9841145fc6fa25a6d9f570e05"
PLATFORM = "linux/amd64"  # that of the cluster, whatever machine builds


class BuildError(Exception):
    pass


def run(*command: str | Path) -> str:
    """Run a command and give back what it printed. Its messages go to the screen as they come."""
    parts = [str(part) for part in command]
    done = subprocess.run(parts, stdout=subprocess.PIPE, text=True)
    if done.returncode:
        raise BuildError(f"`{' '.join(parts)}` ended with status {done.returncode}\n{done.stdout}".rstrip())
    return done.stdout


def commit_id(commit: str) -> str:
    """The full name of `commit`, which has to be known and to hold the recipe."""
    try:
        sha = run("git", "-C", ROOT, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}")
    except BuildError:
        raise BuildError(f"{commit}: no such commit") from None
    sha = sha.strip()
    if not run("git", "-C", ROOT, "ls-tree", "--name-only", sha, "--", RECIPE).strip():
        raise BuildError(f"{commit}: has no recipe {RECIPE}")
    return sha


def prepare(sha: str, work: Path) -> tuple[Path, Path, str]:
    """A new clone at `sha` and the build context made from it: the clone, the context, the version."""
    clone, context = work / "clone", work / "context"
    run("git", "clone", "--quiet", "--no-checkout", ROOT, clone)
    run("git", "-C", clone, "checkout", "--quiet", "--detach", sha)
    run("uv", "build", "--quiet", "--wheel", "--out-dir", context, clone)
    run(
        "uv", "export", "--quiet", "--project", clone, "--locked", "--no-dev", "--no-emit-project",
        "--output-file", context / "requirements.txt",
    )  # fmt: skip
    shutil.copyfile(clone / "uv.lock", context / "uv.lock")
    wheels = list(context.glob("*.whl"))
    if len(wheels) != 1:
        raise BuildError(f"the build left {len(wheels)} wheels, one is needed")
    return clone, context, wheels[0].name.split("-")[1]


def convert(clone: Path, context: Path, sha: str, version: str, work: Path, name: str) -> None:
    """Build the recipe with Docker and turn the result into the file `work / name`."""
    tag = f"hydro-fetch-build:{sha[:12]}-{os.getpid()}"
    run(
        "docker", "build", "--platform", PLATFORM, "--provenance=false", "--file", clone / RECIPE,
        "--build-arg", f"COMMIT={sha}", "--build-arg", f"VERSION={version}", "--tag", tag, context,
    )  # fmt: skip
    try:
        run("docker", "save", "--output", work / "image.tar", tag)
    finally:
        run("docker", "image", "rm", tag)
    # Apptainer unpacks the image; all of that stays beside the output and not in the container.
    for folder in ("cache", "tmp"):
        (work / folder).mkdir()
    # Apptainer needs a known user, so it runs as root and hands what it wrote back to the owner of /work.
    script = (
        "trap 'chown -R --reference=/work /work' EXIT; "
        'apptainer build "/work/$1" docker-archive:/work/image.tar'
    )
    run(
        "docker", "run", "--rm", "--platform", PLATFORM, "--volume", f"{work}:/work",
        "--env", "APPTAINER_CACHEDIR=/work/cache", "--env", "APPTAINER_TMPDIR=/work/tmp",
        "--entrypoint", "sh", APPTAINER, "-c", script, "sh", name,
    )  # fmt: skip


def build(commit: str, output: Path) -> tuple[Path, str]:
    """Put the image file of `commit` and its digest into `output`; give back both."""
    sha = commit_id(commit)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    # Inside `output`, so that the finished file is moved and not copied.
    with tempfile.TemporaryDirectory(prefix=".build-", dir=output) as scratch:
        work = Path(scratch)
        clone, context, version = prepare(sha, work)
        name = f"hydro-fetch-{version}.sif"
        convert(clone, context, sha, version, work, name)
        with (work / name).open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        (work / f"{name}.sha256").write_text(f"{digest}  {name}\n", encoding="utf-8")
        for finished in (f"{name}.sha256", name):
            os.replace(work / finished, output / finished)
    return output / name, digest


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--commit", required=True, help="the commit the image is built from")
    parser.add_argument("--output", required=True, type=Path, metavar="DIR", help="where the image file goes")
    options = parser.parse_args(arguments)
    try:
        image, digest = build(options.commit, options.output)
    except BuildError as error:
        print(f"image build failed:\n{error}", file=sys.stderr)
        return 1
    print(f"image: {image}")
    print(f"sha256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
