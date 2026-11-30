"""Точка входа CLI дистилляции: ``python -m iki.brain.distill run [...]``."""

from .run_distill import main

if __name__ == "__main__":
    raise SystemExit(main())
