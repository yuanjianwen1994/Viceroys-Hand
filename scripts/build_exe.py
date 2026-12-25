"""Build standalone single-file Windows executable dist/风暴之城-总督之手.exe."""
from __future__ import annotations

import pathlib
import subprocess
import sys


def main() -> int:
    root = pathlib.Path(__file__).resolve().parent.parent
    make_icon = root / "scripts" / "make_icon.py"
    if not (root / "assets" / "app_icon.ico").exists():
        subprocess.check_call([sys.executable, str(make_icon)], cwd=str(root))

    spec = root / "viceroys_hand.spec"
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(spec)]
    print("Running:", " ".join(cmd))
    subprocess.check_call(cmd, cwd=str(root))

    out = root / "dist" / "风暴之城-总督之手.exe"
    if out.exists():
        size_mb = out.stat().st_size / (1024 * 1024)
        print(f"Built standalone EXE: {out} ({size_mb:.1f} MB)")
        return 0
    print("ERROR: Expected output executable not found:", out)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
