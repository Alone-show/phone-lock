"""PyInstaller entry point shared by the GUI and console executables."""

from phonelock.cli import main

if __name__ == "__main__":
    raise SystemExit(main())