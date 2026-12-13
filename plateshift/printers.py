# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    key: str
    label: str
    vendor: str         # profile folder name
    machine: str
    default_process: str
    toolheads: int      # how many filaments it can print at once (toolheads, or slots on one nozzle)
    suffix: str         # added to output file names
    note: str = ""
    slicers: tuple[str, ...] = ("Flash Studio", "OrcaSlicer")  # offered under "Then open in"
    # other (machine, process) names the same printer goes by in other slicers
    alternatives: tuple[tuple[str, str], ...] = ()
    # what one filament position is called: "Toolhead", "Slot" (one nozzle fed by a
    # colour unit) or "Filament" (single colour). empty: worked out from toolheads
    slot: str = ""
    # version labels flash studio 2.4.2 writes; it rejects newer files
    file_version: str = "02.06.00.51"
    orca_version: str = "2.4.2"

    def preset_names(self) -> list[tuple[str, str]]:
        return [(self.machine, self.default_process), *self.alternatives]

    @property
    def slot_word(self) -> str:
        return self.slot or ("Toolhead" if self.toolheads > 1 else "Filament")


CREALITY_NOTE = ("Creality Print and OrcaSlicer name some printers differently, so a project made with "
                 "one slicer's profiles can open in the other as a project printer.")
CREALITY_PRINT = ("Creality Print",)
CFS_NOTE = "One nozzle fed by the CFS: colours sharing a slot print in that slot's filament."


def _creality(key: str, label: str, suffix: str, names: list[tuple[str, str]], colours: int = 1,
              slicers: tuple[str, ...] = ("Creality Print", "OrcaSlicer")) -> Target:
    """a creality printer; `names` lists (machine, process) preset names, orcaslicer's first,
    so projects line up with orca presets based on them, then creality print's"""
    (machine, process), *others = names
    multi = colours > 1
    return Target(key, label if multi else f"{label} (single colour)", "Creality", machine, process,
                  colours, suffix, note=CFS_NOTE if multi else CREALITY_NOTE,
                  slicers=slicers, alternatives=tuple(others),
                  slot="Slot" if multi else "")


def _same_names(machine: str, process: str) -> list[tuple[str, str]]:
    return [(machine, process)]


TARGETS = [
    Target("c5p", "Flashforge Creator 5 Pro", "Flashforge",
           "Flashforge Creator 5 Pro 0.4 nozzle", "0.20mm Standard @FF C5", 4, "C5P"),
    Target("c5", "Flashforge Creator 5", "Flashforge",
           "Flashforge Creator 5 0.4 nozzle", "0.20mm Standard @FF C5", 4, "C5"),
    # one nozzle, four colours through the built-in IFS
    Target("ad5x", "Flashforge AD5X", "Flashforge",
           "Flashforge AD5X 0.4 nozzle", "0.20mm Standard @FF AD5X", 4, "AD5X",
           note="One nozzle fed by the IFS: colours sharing a slot print in that slot's filament.",
           slot="Slot"),
    Target("ad5m", "Flashforge Adventurer 5M (single colour)", "Flashforge",
           "Flashforge Adventurer 5M 0.4 Nozzle", "0.20mm Standard @Flashforge AD5M 0.4 Nozzle", 1, "AD5M"),
    Target("ad5mpro", "Flashforge Adventurer 5M Pro (single colour)", "Flashforge",
           "Flashforge Adventurer 5M Pro 0.4 Nozzle", "0.20mm Standard @Flashforge AD5M Pro 0.4 Nozzle", 1,
           "AD5M Pro"),
    Target("a5", "Flashforge Adventurer A5 (single colour)", "Flashforge",
           "Flashforge Adventurer A5 0.4 nozzle", "0.20mm Standard @FF Adventurer A5 0.4 nozzle", 1, "A5"),
    Target("g4", "Flashforge Guider 4", "Flashforge",
           "Flashforge Guider4 0.4 nozzle", "0.20mm Standard @FF G4", 4, "G4",
           note="One nozzle fed by the IFS: colours sharing a slot print in that slot's filament.",
           slot="Slot"),
    Target("g4pro", "Flashforge Guider 4 Pro", "Flashforge",
           "Flashforge Guider4 Pro 0.4 nozzle", "0.20mm Standard @FF G4P", 4, "G4 Pro",
           note="One nozzle fed by the IFS: colours sharing a slot print in that slot's filament.",
           slot="Slot"),
    Target("g3u", "Flashforge Guider 3 Ultra", "Flashforge",
           "Flashforge Guider 3 Ultra 0.4 Nozzle", "0.20mm Standard @Flashforge G3U 0.4 Nozzle", 2, "G3U"),

    # creality K1 series, without and with the CFS colour unit
    _creality("k1", "Creality K1", "K1", [
        ("Creality K1 (0.4 nozzle)", "0.20mm Standard @Creality K1 (0.4 nozzle)"),
        ("Creality K1 0.4 nozzle", "0.20mm Standard @Creality K1 0.4 nozzle")]),
    _creality("k1c", "Creality K1C", "K1C", [
        ("Creality K1C 0.4 nozzle", "0.20mm Standard @Creality K1C"),
        ("Creality K1C 0.4 nozzle", "0.20mm Standard @Creality K1C 0.4 nozzle")]),
    _creality("k1se", "Creality K1 SE", "K1 SE",
              _same_names("Creality K1 SE 0.4 nozzle", "0.20mm Standard @Creality K1 SE")),
    _creality("k1max", "Creality K1 Max", "K1 Max", [
        ("Creality K1 Max (0.4 nozzle)", "0.20mm Standard @Creality K1Max (0.4 nozzle)"),
        ("Creality K1 Max 0.4 nozzle", "0.20mm Standard @Creality K1 Max 0.4 nozzle")]),
    _creality("k1cfs", "Creality K1 + CFS", "K1 CFS",
              _same_names("Creality K1_CFS-C 0.4 nozzle", "0.20mm Standard @Creality K1_CFS-C 0.4 nozzle"), 4),
    _creality("k1ccfs", "Creality K1C + CFS", "K1C CFS",
              _same_names("Creality K1C_CFS-C 0.4 nozzle", "0.20mm Standard @Creality K1C_CFS-C 0.4 nozzle"), 4),
    _creality("k1secfs", "Creality K1 SE + CFS", "K1 SE CFS",
              _same_names("Creality K1 SE_CFS-C 0.4 nozzle", "0.20mm Standard @Creality K1 SE_CFS-C 0.4 nozzle"), 4),
    _creality("k1maxcfs", "Creality K1 Max + CFS", "K1 Max CFS",
              _same_names("Creality K1 Max_CFS-C 0.4 nozzle", "0.20mm Standard @Creality K1 Max_CFS-C 0.4 nozzle"), 4),
    # the 2025 editions are only in creality print so far, and their g-code uses its own
    # variables, so orca can neither open nor test slice them
    _creality("k1c2025cfs", "Creality K1C 2025 + CFS", "K1C 2025 CFS",
              _same_names("Creality K1C 2025_CFS-C 0.4 nozzle",
                          "0.20mm Standard @Creality K1C 2025_CFS-C 0.4 nozzle"), 4, CREALITY_PRINT),
    _creality("k1max2025cfs", "Creality K1 Max 2025 + CFS", "K1 Max 2025 CFS",
              _same_names("Creality K1 Max 2025_CFS-C 0.4 nozzle",
                          "0.20mm Standard @Creality K1 Max 2025_CFS-C 0.4 nozzle"), 4, CREALITY_PRINT),

    # creality K2 series: one profile with or without CFS units; one CFS (4 colours) assumed
    _creality("k2", "Creality K2", "K2",
              _same_names("Creality K2 0.4 nozzle", "0.20mm Standard @Creality K2 0.4 nozzle"), 4),
    _creality("k2plus", "Creality K2 Plus", "K2 Plus",
              _same_names("Creality K2 Plus 0.4 nozzle", "0.20mm Standard @Creality K2 Plus 0.4 nozzle"), 4),
    _creality("k2pro", "Creality K2 Pro", "K2 Pro",
              _same_names("Creality K2 Pro 0.4 nozzle", "0.20mm Standard @Creality K2 Pro 0.4 nozzle"), 4),
    _creality("k2se", "Creality K2 SE", "K2 SE",
              _same_names("Creality K2 SE 0.4 nozzle", "0.20mm Standard @Creality K2 SE 0.4 nozzle"), 4),

    # creality sparkx: four colours assumed
    _creality("sparkxi7", "Creality SparkX i7", "SparkX i7", [
        ("Creality SPARKX i7 0.4 nozzle", "0.20mm Standard @Creality SPARKX i7 0.4 nozzle"),
        ("SPARKX i7 0.4 nozzle", "0.20mm Standard @SPARKX i7 0.4 nozzle")], 4),
    _creality("sparkxi8", "Creality SparkX i8", "SparkX i8",
              _same_names("SPARKX i8 0.4 nozzle", "0.20mm Standard @SPARKX i8 0.4 nozzle"), 4, CREALITY_PRINT),

    # snapmaker U1: four toolheads that swap in; profiles from orcaslicer
    Target("u1", "Snapmaker U1", "Snapmaker", "Snapmaker U1 (0.4 nozzle)",
           "0.20 Standard @Snapmaker U1 (0.4 nozzle)", 4, "U1", slicers=("OrcaSlicer",)),

    # one nozzle; elegoo's CANVAS feeds it four filaments. the same profile does both
    Target("cc", "Elegoo Centauri Carbon (single colour)", "Elegoo", "Elegoo Centauri Carbon 0.4 nozzle",
           "0.20mm Standard @Elegoo CC 0.4 nozzle", 1, "CC", slicers=("OrcaSlicer",)),
    Target("cccanvas", "Elegoo Centauri Carbon + CANVAS", "Elegoo", "Elegoo Centauri Carbon 0.4 nozzle",
           "0.20mm Standard @Elegoo CC 0.4 nozzle", 4, "CC CANVAS", slicers=("OrcaSlicer",),
           note="One nozzle fed by the CANVAS: colours sharing a slot print in that slot's filament.",
           slot="Slot"),
]

BY_KEY = {t.key: t for t in TARGETS}

# the hottest each printer's nozzle and bed go (°C), from the makers' published specs
# (checked 2026-12-13). where the maker's own pages disagree the higher figure is
# used: a limit set too low would make a print colder than its filament needs. a
# printer left out, or a 0, has no limit, as before
HEAT_LIMITS: dict[str, tuple[int, int]] = {
    "c5p": (320, 120), "c5": (320, 120), "ad5x": (300, 110), "ad5m": (280, 110), "ad5mpro": (280, 110),
    "g3u": (350, 120), "g4pro": (320, 0),
    "k1": (300, 100), "k1c": (300, 100), "k1se": (300, 100), "k1max": (300, 120),
    "k1cfs": (300, 100), "k1ccfs": (300, 100), "k1secfs": (300, 100), "k1maxcfs": (300, 120),
    "k2": (300, 100), "k2plus": (350, 120), "k2pro": (300, 110), "k2se": (300, 100),
    "sparkxi7": (300, 100), "sparkxi8": (300, 100),
    "u1": (300, 100),
    "cc": (320, 110), "cccanvas": (320, 110),
}


def heat_limits(target: Target) -> tuple[int, int]:
    """(nozzle, bed) maximum in °C; 0 where it isn't known"""
    return HEAT_LIMITS.get(target.key, (0, 0))
