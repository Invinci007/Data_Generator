"""PyInstaller entry point for the console build (tdg.exe): command line, prerequisite check, Oracle probe."""
import multiprocessing

from tdg.tdg import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # in an .exe, a worker process of parallel generation stops here and does its work
    raise SystemExit(main())
