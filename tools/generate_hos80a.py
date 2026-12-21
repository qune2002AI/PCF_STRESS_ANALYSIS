#!/usr/bin/env python3
"""Regenerate stress/samples/HOS-80A.pcf.

The parser and the modelling conventions live in tools/generate_samples.py,
which also builds HOR-80A; this keeps the historical entry point working:

    python tools/generate_hos80a.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from generate_samples import main      # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["--line", "HOS-80A"]))
