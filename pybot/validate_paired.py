"""Compatibility command for ``python -m spicesim.validate --paired``."""
from __future__ import annotations

import sys

from spicesim.validate import (make_paired_jobs as make_jobs, parse_args,
                              prepare_paired_validation as prepare,
                              paired_report as report, run_paired_validation as run_validation)


def main(argv=None):
    args = parse_args(["--paired", *(sys.argv[1:] if argv is None else argv)])
    run_validation(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
