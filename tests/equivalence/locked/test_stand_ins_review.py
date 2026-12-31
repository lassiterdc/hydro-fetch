"""Review tests: the stored legacy shell scripts run to their downloads against the stand-ins."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..stand_ins import StandIns

REPO = Path(__file__).resolve().parents[3]
STORED = REPO / "tests/equivalence/extractions/_old_code_to_refactor/hpc"
LEGACY_HPC = REPO / "_old_code_to_refactor/hpc"


def _run_script(tmp_path: Path, name: str, replacements: dict[str, str]):
    """Run one stored script with its two sourced files, with the cluster's root moved into tmp_path."""
    stand_ins = StandIns(tmp_path / "stand_ins")
    work = tmp_path / "work"
    work.mkdir()
    texts = {
        name: next((STORED / name).glob("*.txt")).read_text(encoding="utf-8-sig"),
        "__utils.sh": (LEGACY_HPC / "__utils.sh").read_text(encoding="utf-8"),
        "__directories.sh": (LEGACY_HPC / "__directories.sh").read_text(encoding="utf-8"),
    }
    for file_name, text in texts.items():
        for old, new in {"/project/quinnlab/dcl3nd/": f"{work}/", **replacements}.items():
            text = text.replace(old, new)
        (work / file_name).write_text(text, encoding="utf-8")
    completed = subprocess.run(
        ["bash", name],
        cwd=work,
        env={"PATH": stand_ins.path, "SLURM_ARRAY_TASK_ID": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return stand_ins, work, completed


def test_the_mesonet_script_requests_and_writes_every_listed_file(tmp_path):
    stand_ins, work, completed = _run_script(
        tmp_path, "c_download_mrms_mesonet.sh", {"not_before_date=20240927": "not_before_date=20250101"}
    )

    assert completed.returncode == 0, completed.stderr
    assert "not found" not in completed.stderr and "No such file" not in completed.stderr, completed.stderr
    base = "https://mtarchive.geol.iastate.edu/2025/01/01/mrms/ncep/PrecipRate/"
    names = [f"MRMS_PrecipRate_20250101-{hour}0000.grib2.gz" for hour in ("00", "01")]
    assert stand_ins.addresses("wget") == [base, *(base + name for name in names)]
    assert sorted(path.name for path in work.rglob("*.grib2")) == [name[:-3] for name in names]
