"""scripts/check_package.py on a built pair, and on copies of it with one thing wrong."""

from __future__ import annotations

import importlib.util
import sys
import tarfile
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_package", ROOT / "scripts" / "check_package.py")
check_package = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_package)

# A build stages files in the checkout, so under xdist one process does all the builds of this file.
pytestmark = pytest.mark.xdist_group("build")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    folder = tmp_path_factory.mktemp("dist")
    # The build tools of this environment, so that a test run downloads nothing.
    check_package.build(folder, "--no-build-isolation", "--python", sys.executable)
    return check_package.pair(folder)


def changed(built, folder, keep=lambda name: True, add=()):
    """A copy of the pair in `folder`, with `add` put in and only the entries `keep` accepts.

    Names are paths below `src/`, the top folder of the wheel.
    """
    wheel, source = built
    with zipfile.ZipFile(wheel) as old, zipfile.ZipFile(folder / wheel.name, "w") as new:
        for name in old.namelist():
            if keep(name):
                new.writestr(name, old.read(name))
        for name, text in add:
            new.writestr(name, text)
    top = source.name.removesuffix(".tar.gz")
    with tarfile.open(source) as old, tarfile.open(folder / source.name, "w:gz") as new:
        for member in old.getmembers():
            if keep(member.name.removeprefix(f"{top}/src/")):
                new.addfile(member, old.extractfile(member) if member.isfile() else None)
        for name, text in add:
            member = tarfile.TarInfo(f"{top}/src/{name}")
            member.size = len(text.encode())
            new.addfile(member, BytesIO(text.encode()))
    return folder


def test_the_built_pair_matches_the_list(built):
    assert check_package.content_problems(*built) == []


@pytest.mark.parametrize(
    ("change", "cause"),
    [
        (
            {"keep": lambda name: name != "hydro_fetch/product/profile.yaml"},
            "src/hydro_fetch/product/profile.yaml: missing",
        ),
        ({"add": [("hydro_fetch/notes.txt", "x")]}, "hydro_fetch/notes.txt: of no listed kind"),
        (
            {"add": [("hydro_fetch/equivalence/compare.py", "")]},
            "hydro_fetch/equivalence/compare.py: kept out of the package",
        ),
        (
            {"add": [("hydro_fetch/extra.py", "def f():\n    import requests\n")]},
            "imports requests, which is not a declared library",
        ),
        ({"keep": lambda name: not name.endswith(".py")}, "the package is empty"),
    ],
    ids=["data-file", "unlisted-kind", "equivalence", "undeclared-import", "empty"],
)
def test_a_wrong_pair_fails_and_names_the_cause(built, tmp_path, capsys, change, cause):
    assert check_package.main(["--files", str(changed(built, tmp_path, **change))]) == 1
    assert cause in capsys.readouterr().err
