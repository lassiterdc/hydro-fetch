from __future__ import annotations

from hydro_fetch.equivalence import corpus_record as cr
from hydro_fetch.equivalence import retrofit_surface as rs

from ._support import LEGACY, make_repo


def test_lists_modules_and_reports_an_import_of_legacy_code(tmp_path):
    root = make_repo(
        tmp_path,
        {
            f"{LEGACY}/_utils.py": "x = 1\n",
            "src/hydro_fetch/__init__.py": "",
            "src/hydro_fetch/plugin.py": "from tools import helper\n",
            "src/hydro_fetch/bad.py": "import os\nimport _utils\n",
            "src/hydro_fetch/equivalence/__init__.py": "",
            "tools/__init__.py": "",
            "tools/helper.py": "",
        },
    )
    result = rs.check_package(root)
    assert result.findings == (f"src/hydro_fetch/bad.py:2 imports the legacy file {LEGACY}/_utils.py",)
    (root / "src/hydro_fetch/bad.py").write_text("")
    names = rs.check_package(root).figures["files"]
    assert "src/hydro_fetch/plugin.py" in names and "tools/helper.py" in names
    assert not any("equivalence" in name for name in names)


def test_absent_projects_repository_is_not_measured(tmp_path):
    assert isinstance(rs.check_projects(tmp_path, tmp_path / "absent"), cr.NotMeasured)


def test_projects_repository_import_of_legacy_code_is_found(tmp_path):
    root = make_repo(tmp_path / "a", {f"{LEGACY}/_utils.py": "x = 1\n"})
    projects = make_repo(tmp_path / "b", {"run.py": "from _utils import x\n"})
    assert "run.py:1" in rs.check_projects(root, projects).findings[0]
