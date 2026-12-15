# SPDX-License-Identifier: AGPL-3.0-or-later
"""Converting files, the same way from the window and the command line.

For each source: where its copies go (one, or one per plate, never over an earlier copy
unless asked), converting it, its load sheet, and a test slice that keeps the g-code for
sending and works out what the print costs. A bad file is noted and the rest go on; a
stop ends the run between steps, and a test slice at once. What happens is told to an
Events object, so the window and the command line each say it in their own words."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import loadsheet, testslice
from .convert import (SPLIT, ConversionError, ConvertOptions, Report, convert, default_output, plate_names,
                      plate_output, unique_output)
from .price import filament_total
from .printers import Target
from .profiles import ProfileLibrary

__all__ = ["SPLIT", "Events", "FileResult", "Job", "explain", "outputs_for", "run", "run_file"]


def explain(exc: BaseException) -> str:
    """a problem in words: ours say what's wrong already; anything else says what it was
    and asks to be told about it"""
    if isinstance(exc, (ConversionError, OSError)):
        return str(exc)
    return f"unexpected problem ({type(exc).__name__}: {exc}). Please report this with the file."


@dataclass
class Job:
    """what to do with each file"""
    target: Target
    lib: ProfileLibrary
    options: ConvertOptions = field(default_factory=ConvertOptions)
    split: bool = False                       # a file per plate (options.plates, or every one)
    outputs: dict[Path, Path] = field(default_factory=dict)   # a source's copy, where it was chosen
    folder: Path | None = None                # copies go here rather than beside their sources
    overwrite: bool = False                   # replace an earlier copy rather than keep both
    load_sheet: bool = False                  # save one beside each copy
    tester: object | None = None              # test slice with this slicer (slicers.Slicer)
    keep: Callable[[], Path] | None = None    # a folder for the test slice's g-code, to send later
    currency: str = "$"


@dataclass
class FileResult:
    """what came of one copy: converted, or why not, and its test slice"""
    source: Path
    target: Target
    output: Path | None = None
    report: Report | None = None
    error: str = ""                           # why it wasn't converted
    stopped: bool = False                     # never got to: the run was stopped first
    sheet: Path | None = None
    slice: testslice.SliceResult | None = None
    gcode: list[Path] = field(default_factory=list)
    sliced: tuple[int, int] | None = None     # testslice.stamp() of the project as it was sliced
    cost: tuple[float, int] | None = None     # filament cost, and how many filaments had no price
    currency: str = "$"
    notes: list[str] = field(default_factory=list)   # what went wrong beside it (the sheet not saved)

    @property
    def name(self) -> str:
        return (self.output or self.source).name

    @property
    def converted(self) -> bool:
        return self.output is not None and not self.error

    @property
    def slice_failed(self) -> bool:
        return self.slice is not None and not self.slice.ok

    @property
    def ok(self) -> bool:
        return self.converted and not self.slice_failed

    @property
    def warnings(self) -> list[str]:
        return (list(self.report.warnings) if self.report else []) + self.notes

    @property
    def swaps(self) -> list[str]:
        return self.report.swap_lines() if self.report else []

    @property
    def changes(self) -> list:
        return list(self.report.changes) if self.report else []


class Events:
    """what a front end is told as a run goes; each does nothing unless overridden"""

    def converting(self, source: Path, number: int, total: int) -> None:
        pass

    def converted(self, result: FileResult) -> None:
        pass

    def failed(self, result: FileResult) -> None:
        pass

    def slicing(self, result: FileResult, slicer) -> None:
        pass

    def sliced(self, result: FileResult) -> None:
        pass

    def done(self, result: FileResult) -> None:
        """one copy finished with, test slice and all"""

    def step(self) -> None:
        """one step further: a conversion or a test slice (or one that won't happen now)"""


def outputs_for(source: Path, job: Job) -> list[tuple[list[int] | None, Path]]:
    """(plates, copy) for each copy of `source`: a copy you chose is used as it is; the
    others never replace an earlier one unless the job says to overwrite"""
    chosen = job.outputs.get(source)
    base = chosen or default_output(source, job.target)
    if chosen is None and job.folder is not None:
        base = job.folder / base.name
    fresh = (lambda p: p) if job.overwrite else unique_output
    if job.split:
        numbers = job.options.plates or range(1, len(plate_names(source)) + 1)
        return [([n], fresh(plate_output(base, n))) for n in numbers]
    return [(job.options.plates, base if chosen is not None else fresh(base))]


def _stopped(stop) -> bool:
    return stop is not None and stop.is_set()


def run(files: Iterable[Path], job: Job, events: Events | None = None, stop=None) -> list[FileResult]:
    """convert each file as the job says; stop: a threading.Event, checked between steps"""
    events = events or Events()
    files = [Path(f) for f in files]
    results: list[FileResult] = []
    for number, source in enumerate(files, start=1):
        if _stopped(stop):
            results.append(FileResult(source, job.target, stopped=True))
            continue
        events.converting(source, number, len(files))
        results += run_file(source, job, events, stop)
    return results


def run_file(source: Path, job: Job, events: Events | None = None, stop=None) -> list[FileResult]:
    """one file's copies (one per plate when split), each with its sheet and test slice"""
    events = events or Events()
    source = Path(source)
    steps = 2 if job.tester is not None else 1
    try:
        planned = outputs_for(source, job)
    except Exception as exc:  # a file too damaged to count its plates
        failed = FileResult(source, job.target, error=explain(exc))
        events.failed(failed)
        events.step()
        return [failed]
    results: list[FileResult] = []
    for done, (plates, output) in enumerate(planned):
        if _stopped(stop):
            results.append(FileResult(source, job.target, stopped=True))
            break
        try:
            report = convert(source, output, job.target, job.lib, dataclasses.replace(job.options, plates=plates))
        except Exception as exc:  # one bad file mustn't stop the rest
            failed = FileResult(source, job.target, error=explain(exc))
            results.append(failed)
            events.failed(failed)
            for _ in range((len(planned) - done) * steps):
                events.step()
            break  # the same problem would stop every plate
        result = FileResult(source, job.target, output=report.output, report=report, currency=job.currency)
        results.append(result)
        if job.load_sheet:
            try:
                result.sheet = loadsheet.write(report)
            except OSError as exc:
                result.notes.append(f"couldn't save the load sheet ({exc})")
        events.converted(result)
        events.step()
        if job.tester is not None and not _stopped(stop):
            _test_slice(result, job, events, stop)
        events.done(result)
    return results


def _test_slice(result: FileResult, job: Job, events: Events, stop) -> None:
    report = result.report
    assert report is not None   # only a converted copy is test sliced
    events.slicing(result, job.tester)
    # what was sliced: if the project is changed in the slicer after this, sending slices it again
    result.sliced = testslice.stamp(report.output)
    sliced = testslice.run(job.tester, report.output, keep=job.keep() if job.keep else None, stop=stop)
    if not sliced.ok and _stopped(stop):
        result.sliced = None   # stopped part way: not test sliced at all
        events.step()
        return
    result.slice, result.gcode = sliced, list(sliced.gcode)
    if sliced.ok:
        result.cost = filament_total(sliced.grams_each, report.prices)
        if result.sheet is not None:
            try:
                loadsheet.write(report, sliced.grams_each)
            except OSError:
                pass   # the sheet without weights is still there
    events.sliced(result)
    events.step()
