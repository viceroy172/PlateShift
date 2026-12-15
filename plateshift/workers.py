# SPDX-License-Identifier: AGPL-3.0-or-later
"""Spreading slow work over the computer's cores.

Each job runs in a process of its own: Python runs one thread at a time within a process,
so threads wouldn't help, and separate processes leave the window free to carry on too.
Starting them takes about half a second, so small jobs are done here instead. Where
processes can't be started at all, everything is done here, one job after another."""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool


def cores() -> int:
    return os.cpu_count() or 1


def map_all(fn, jobs, workers: int | None = None) -> list:
    """[fn(job) for job in jobs], spread over up to `workers` processes (all the cores when
    not given). fn has to be a module's own function, so another process can find it"""
    jobs = list(jobs)
    count = min(len(jobs), workers or cores())
    if count <= 1:
        return [fn(job) for job in jobs]
    try:
        with ProcessPoolExecutor(max_workers=count) as pool:
            return list(pool.map(fn, jobs))
    except (BrokenProcessPool, OSError):
        return [fn(job) for job in jobs]   # no processes to be had: here, one by one
