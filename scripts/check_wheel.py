"""Exercise one built wheel from a clean directory before artifact upload."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--tag", help="release tag, e.g. v0.2.0")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    if args.tag is not None and args.tag != f"v{version}":
        raise SystemExit("release tag differs from project version")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        env = work / "venv"
        venv.EnvBuilder(with_pip=True).create(env)
        binary = env / ("Scripts" if os.name == "nt" else "bin")
        python = binary / ("python.exe" if os.name == "nt" else "python")
        riskroll = binary / ("riskroll.exe" if os.name == "nt" else "riskroll")
        clean = os.environ.copy()
        clean.pop("PYTHONPATH", None)
        clean.pop("PYTHONHOME", None)

        def run(*cmd, expected=0):
            result = subprocess.run(
                cmd, cwd=work, env=clean, stdout=subprocess.PIPE, encoding="utf-8"
            )
            if result.returncode != expected:
                raise SystemExit(
                    f"unexpected exit {result.returncode} for {cmd[0]}\n{result.stdout}"
                )
            return result.stdout.strip()

        run(python, "-m", "pip", "install", "--no-index", "--no-deps", args.wheel.resolve())
        metadata = run(
            python, "-c", "from importlib.metadata import version; print(version('riskroll'))"
        )
        if metadata != version or run(riskroll, "--version") != version:
            raise SystemExit("wheel metadata or CLI version differs from project version")
        report = json.loads(
            run(
                riskroll,
                "status",
                "--file",
                ROOT / "examples/deployments-and-pods.json",
                "--include-pods",
                "--require-ready",
                expected=1,
            )
        )
        if report["gate"]["passed"] is not False or report["deployments"][0]["state"] != "degraded":
            raise SystemExit("installed CLI did not detect the degraded example")
        # Exercise the installed package with no source checkout on sys.path.
        shutil.copytree(
            ROOT / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__")
        )
        (work / "scripts").mkdir()
        shutil.copyfile(ROOT / "scripts/kind_smoke.py", work / "scripts/kind_smoke.py")
        run(python, "-m", "unittest", "discover", "-s", "tests")
        print(f"Verified {args.wheel.name} at version {version}")


if __name__ == "__main__":
    main()
