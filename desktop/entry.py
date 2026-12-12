"""Punto de entrada del ejecutable de Windows (PyInstaller)."""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.desktop.launcher import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
