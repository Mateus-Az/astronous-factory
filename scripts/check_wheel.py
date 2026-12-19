"""Builds the wheel, installs it in an environment of its own and delivers one change with it, away from `src/`.

Run it with the Python the wheel has to work on. It needs the network: pip fetches the build tools and PyYAML.
"""

import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = "Scripts" if sys.platform == "win32" else "bin"
DELIVERY = "tests.e2e.test_journeys.JourneyTest.test_request_reaches_main_after_a_person_approves"
WHERE = "import astronous, sys; print(astronous.__file__); sys.exit(not astronous.__file__.startswith(sys.prefix))"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="astronous-wheel-", ignore_cleanup_errors=True) as folder:
        root = Path(folder).resolve()
        environment = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
        environment["ASTRONOUS_HOME"] = str(root / "home")

        def run(*command: str | Path, where: Path = root) -> None:
            print("$", *command, flush=True)
            subprocess.run([str(part) for part in command], cwd=where, env=environment, check=True)

        run(sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps", "--wheel-dir", root, ROOT)
        (wheel,) = root.glob("*.whl")
        venv.create(root / "venv", with_pip=True)
        python = root / "venv" / PROGRAMS / "python"
        astronous = root / "venv" / PROGRAMS / "astronous"
        run(python, "-m", "pip", "install", "--quiet", wheel)
        run(python, "-c", WHERE)
        for arguments in (("--help",), ("init",), ("validate",)):
            run(astronous, *arguments)
        run(python, "-m", "unittest", "-v", DELIVERY, where=ROOT)
        print(f"{wheel.name} delivers a change on Python {sys.version.split()[0]}, {sys.platform}")


if __name__ == "__main__":
    main()
