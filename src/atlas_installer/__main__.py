# -*- coding: utf-8 -*-
"""Entry point: ``python -m atlas_installer [stage|retests]`` (run with src/ on sys.path).

stage    -- build the stage folder for the Inno Setup compiler (pipeline/stage.py, main()).
retests  -- re-admit tests dropped by the earlier, too broad filter (pipeline/retests.py).
"""
import runpy
import sys


def run(argv=None):
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "stage"
    if command == "stage":
        from .pipeline.stage import main
        main()
    elif command == "retests":
        runpy.run_module("atlas_installer.pipeline.retests", run_name="__main__")
    else:
        sys.exit("usage: python -m atlas_installer [stage|retests]")


if __name__ == "__main__":
    run()
