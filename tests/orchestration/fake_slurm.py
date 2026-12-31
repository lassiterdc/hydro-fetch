"""Stand-ins for the commands of SLURM, enough for the plugin to send jobs on one machine.

``sbatch`` keeps the arguments and the script of each job as ``{number}.args`` and ``{number}.sh``
and starts the script at once. ``sacct`` says how each job is doing.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SBATCH = """#!{python}
import os, pathlib, subprocess, sys

state = pathlib.Path({state!r})
args = sys.argv[1:]
if "--wrap" in args:
    script = args[args.index("--wrap") + 1]
else:
    script = next((a[len("--wrap="):] for a in args if a.startswith("--wrap=")), None) or sys.stdin.read()
number = 1
while True:
    try:
        os.close(os.open(state / f"{{number}}.args", os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        break
    except FileExistsError:
        number += 1
(state / f"{{number}}.args").write_text("\\n".join(args))
(state / f"{{number}}.sh").write_text(script + "\\n")
subprocess.Popen(
    ["/bin/sh", "-c", f"/bin/sh '{{state}}/{{number}}.sh' > '{{state}}/{{number}}.out' 2>&1; "
     f"echo $? > '{{state}}/{{number}}.exit'"],
    env={{**os.environ, "SLURM_JOB_ID": str(number), "SLURM_JOBID": str(number)}},
    start_new_session=True,
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
print(number)
"""

_SACCT = """#!{python}
import pathlib

for job in pathlib.Path({state!r}).glob("*.args"):
    ended = job.with_suffix(".exit")
    code = ended.read_text().strip() if ended.exists() else ""
    print(job.stem + "|" + ("RUNNING" if not code else "COMPLETED" if code == "0" else "FAILED"))
"""

_SRUN = """#!{python}
import os, sys

args = sys.argv[1:]
while args and args[0].startswith("-"):
    takes_value = args[0] in ("-n", "-c", "-N", "--export", "--jobid")
    args = args[2 if takes_value else 1:]
os.execvp(args[0], args)
"""

_PLAIN = {
    "sacctmgr": "#!/bin/sh\necho lab\n",
    "sinfo": "#!/bin/sh\necho standard\n",
    "scontrol": "#!/bin/sh\n",
    "scancel": "#!/bin/sh\n",
    "squeue": "#!/bin/sh\n",
}


def install(folder: Path) -> tuple[Path, Path]:
    """Write the stand-ins under ``folder``; return the folder for the path and the one of the jobs."""
    commands, state = folder / "bin", folder / "slurm"
    commands.mkdir()
    state.mkdir()
    texts = {
        name: text.format(python=sys.executable, state=str(state))
        for name, text in {"sbatch": _SBATCH, "sacct": _SACCT, "srun": _SRUN}.items()
    }
    for name, text in {**texts, **_PLAIN}.items():
        path = commands / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    return commands, state
