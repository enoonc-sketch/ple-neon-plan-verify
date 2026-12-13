"""Per-discipline playbooks (Rev 3.0 section 2.3 P1, section 5.1).

A playbook names, for one discipline, the standard families that
govern it, the markers that identify its native unit system, the
check-family patterns a verification plan should enumerate, and the
materially different independent-method pairs a calculation should be
re-checked with.

PATTERNS ONLY -- NO FORMULA LIBRARY
    Rev 3.0 section 2.3 forbids a dict of formulas with numeric
    constants pretending to be a complete calculation system for any
    discipline. Each pattern therefore names the applicable standard
    family and the prerequisites (evidence, inputs, method) for the
    check -- never a formula, never a numeric constant. The actual
    calculation lives in recorded, replayable code in the ledger; the
    playbook only says *what kind of check* to enumerate and *what
    evidence* it needs.

No playbook branches on a task id and no playbook carries
task-specific values: the structural patterns are grounded in the
wind check-family kinds (set-out/geometry, catalogue,
capacity-per-scenario, agreement/re-analysis, design-basis) as kinds
and titles only.

``get_playbook`` never raises: any unrecognised discipline name
returns the generic playbook.
"""

import copy

DISCIPLINES = (
    "structural",
    "civil",
    "electrical",
    "mechanical",
    "mixed",
    "unknown",
)

_GENERIC_VERIFICATION = [
    "recompute every value from the ledger, never from the "
    "deliverable text",
    "compare the independent method against the model within a "
    "declared tolerance",
    "trace every result back to a stated input and its evidence",
    "flag any value that is the same in every scenario and demand a "
    "justification note",
]


def _pattern(kind, scope, title, evidence_needed, typical_failures):
    return {
        "kind": kind,
        "scope": scope,
        "title": title,
        "evidence_needed": list(evidence_needed),
        "typical_failures": list(typical_failures),
    }


def _design_basis(standards_note):
    return _pattern(
        "design-basis",
        "model",
        "Design basis matches the governing standard and the task's "
        "stated inputs",
        [
            "governing standard and edition",
            "design inputs as stated in the task, with sources",
            standards_note,
        ],
        [
            "inputs taken from a different edition than the governing "
            "one",
            "a stated input omitted from the design basis",
        ],
    )


def _capacity_per_scenario(demand_note):
    return _pattern(
        "capacity-per-scenario",
        "scenario",
        "Capacity is checked separately for every scenario, with "
        "per-scenario values",
        [
            demand_note,
            "per-scenario capacity",
            "governing scenario identified from the per-scenario "
            "results, not assumed",
        ],
        [
            "one constant pasted across all scenarios",
            "governing scenario assumed instead of found",
        ],
    )


def _agreement():
    return _pattern(
        "agreement/re-analysis",
        "model",
        "Independent re-analysis agrees with the model within the "
        "declared tolerance",
        [
            "independent method description, materially different "
            "from the model method",
            "comparison of results against a declared tolerance",
        ],
        [
            "re-analysis reuses the same code path as the model",
            "agreement claimed without a stated tolerance",
        ],
    )


_STRUCTURAL = {
    "discipline": "structural",
    "standards": [
        "ASCE/SEI 7",
        "IBC",
        "AISC 360",
        "ACI 318",
        "ASCE/SEI 41",
    ],
    "native_system_hints": ["ASCE", "IBC", "AISC", "ACI", "AASHTO"],
    "check_family_patterns": [
        _design_basis("load cases and combinations as stated in the "
                      "task"),
        _pattern(
            "set-out/geometry",
            "model",
            "Geometry and set-out in the model agree with the drawings",
            [
                "drawing dimensions and grid references",
                "model geometry listing",
            ],
            [
                "a dimension read from the wrong sheet",
                "model geometry not updated after a drawing revision",
            ],
        ),
        _pattern(
            "catalogue",
            "model",
            "Member and section catalogue in the model matches the "
            "specified sections",
            [
                "specified member schedule",
                "model member and section listing",
            ],
            [
                "a section substituted without record",
                "catalogue entry with the wrong designation",
            ],
        ),
        _capacity_per_scenario("per-scenario demand"),
        _agreement(),
    ],
    "independent_method_pairs": [
        [
            "analytic hand calculation from the governing code clauses",
            "finite-element model built independently",
        ],
        [
            "spreadsheet re-analysis driven from the ledger",
            "model output read back from the deliverable",
        ],
        [
            "equilibrium check from free-body diagrams",
            "software analysis of the same structure",
        ],
    ],
    "verification_patterns": [
        "check the per-scenario values, not just the governing one",
        "confirm the catalogue entry for every member that governs",
        "confirm geometry against the drawings before trusting any "
        "capacity",
    ] + _GENERIC_VERIFICATION,
}

_CIVIL = {
    "discipline": "civil",
    "standards": [
        "AASHTO LRFD",
        "Eurocode 7",
        "ACI 318",
        "ASCE/SEI 7",
    ],
    "native_system_hints": ["AASHTO", "EUROCODE", "EN ", "ACI", "ASCE"],
    "check_family_patterns": [
        _design_basis("geotechnical report and site investigation "
                      "summary"),
        _pattern(
            "foundation",
            "model",
            "Foundation type, bearing stratum and founding level "
            "match the geotechnical report",
            [
                "geotechnical report with bearing stratum and "
                "groundwater level",
                "foundation schedule and founding levels",
            ],
            [
                "founding level set above the bearing stratum",
                "groundwater level ignored in the bearing check",
            ],
        ),
        _pattern(
            "settlement",
            "scenario",
            "Settlement is checked for every loading scenario and "
            "soil profile",
            [
                "per-scenario loading",
                "soil profile and compressibility parameters with "
                "sources",
            ],
            [
                "settlement checked for one scenario only",
                "a soil layer omitted from the profile",
            ],
        ),
        _capacity_per_scenario("per-scenario foundation loading"),
        _agreement(),
    ],
    "independent_method_pairs": [
        [
            "bearing-capacity calculation from the geotechnical "
            "parameters",
            "independent settlement analysis from the same borehole "
            "data",
        ],
        [
            "hand calculation of foundation loads",
            "geotechnical software model built independently",
        ],
    ],
    "verification_patterns": [
        "confirm the bearing stratum against the borehole logs",
        "confirm settlement for the worst soil profile, not the "
        "average one",
    ] + _GENERIC_VERIFICATION,
}

_ELECTRICAL = {
    "discipline": "electrical",
    "standards": [
        "NEC (NFPA 70)",
        "IEEE 141",
        "IEEE 242",
        "NFPA 110",
    ],
    "native_system_hints": ["NEC", "NFPA", "IEEE"],
    "check_family_patterns": [
        _design_basis("connected load list and service characteristics "
                      "as stated in the task"),
        _pattern(
            "load",
            "model",
            "Load schedule and demand factors match the connected loads",
            [
                "connected load list with ratings",
                "demand factors with their standard reference",
            ],
            [
                "a connected load omitted from the schedule",
                "demand factor applied to the wrong load class",
            ],
        ),
        _pattern(
            "short-circuit",
            "scenario",
            "Short-circuit current is checked at every fault location "
            "and scenario",
            [
                "source impedance and fault locations",
                "per-location short-circuit current",
            ],
            [
                "fault current checked at one location only",
                "source impedance taken from the wrong service data",
            ],
        ),
        _pattern(
            "cable",
            "model",
            "Cable sizing, voltage drop and protection coordination "
            "match the load schedule",
            [
                "load schedule",
                "cable schedule with lengths and installation method",
                "protective device ratings",
            ],
            [
                "voltage drop checked for the shortest run only",
                "protection device rating above the cable ampacity",
            ],
        ),
        _agreement(),
    ],
    "independent_method_pairs": [
        [
            "hand calculation of fault current from the source "
            "impedance",
            "power-system software short-circuit study",
        ],
        [
            "spreadsheet load and voltage-drop check from the ledger",
            "independent panel schedule built from the drawings",
        ],
    ],
    "verification_patterns": [
        "check fault current at every location, not just the service "
        "entrance",
        "confirm voltage drop on the longest run",
    ] + _GENERIC_VERIFICATION,
}

_MECHANICAL = {
    "discipline": "mechanical",
    "standards": [
        "ASME BPVC",
        "ASHRAE 90.1",
        "ASHRAE Handbook",
        "API 610",
    ],
    "native_system_hints": ["ASME", "ASHRAE", "API"],
    "check_family_patterns": [
        _design_basis("design conditions and operating schedule as "
                      "stated in the task"),
        _pattern(
            "equipment",
            "model",
            "Equipment selection matches the specified duty and "
            "operating conditions",
            [
                "specified duty and operating conditions",
                "equipment schedule with selected ratings",
            ],
            [
                "equipment selected for design duty only, ignoring "
                "part-load operation",
                "selected rating below the specified duty",
            ],
        ),
        _pattern(
            "thermal",
            "scenario",
            "Thermal load is checked for every operating scenario",
            [
                "per-scenario operating conditions",
                "thermal load per scenario",
            ],
            [
                "thermal load checked for design conditions only",
                "one scenario's load pasted across all scenarios",
            ],
        ),
        _pattern(
            "piping",
            "model",
            "Piping layout, supports and pressure drop match the "
            "equipment schedule",
            [
                "equipment schedule",
                "piping layout with lengths, fittings and elevations",
            ],
            [
                "pressure drop checked for the shortest run only",
                "a fitting or elevation change omitted from the run",
            ],
        ),
        _agreement(),
    ],
    "independent_method_pairs": [
        [
            "hand calculation of the thermal load from the design "
            "conditions",
            "independent HVAC load software run",
        ],
        [
            "spreadsheet pump and pipe pressure-drop check from the "
            "ledger",
            "equipment vendor selection software run independently",
        ],
    ],
    "verification_patterns": [
        "check the thermal load for every operating scenario",
        "confirm pressure drop on the longest run",
    ] + _GENERIC_VERIFICATION,
}

_MIXED = {
    "discipline": "mixed",
    "standards": [
        "ASCE/SEI 7",
        "NEC (NFPA 70)",
        "ASHRAE 90.1",
        "AASHTO LRFD",
    ],
    "native_system_hints": ["ASCE", "NEC", "ASHRAE", "AASHTO", "IEEE"],
    "check_family_patterns": [
        _design_basis("cross-discipline design inputs as stated in "
                      "the task"),
        _pattern(
            "interface",
            "model",
            "Discipline interfaces agree: loads, spaces and services "
            "handed across match on both sides",
            [
                "interface schedule listing what each discipline "
                "hands over",
                "receiving discipline's design basis for the same "
                "items",
            ],
            [
                "a load handed over with the wrong magnitude or "
                "location",
                "a service routed through space another discipline "
                "already occupies",
            ],
        ),
        _capacity_per_scenario("per-scenario demand from each "
                               "discipline"),
        _agreement(),
    ],
    "independent_method_pairs": [
        [
            "analytic hand calculation from the governing code clauses",
            "independent software model built by a second discipline "
            "check",
        ],
        [
            "spreadsheet re-analysis driven from the ledger",
            "model output read back from the deliverable",
        ],
    ],
    "verification_patterns": [
        "check every interface from both sides, not just the sending "
        "one",
        "confirm the governing scenario per discipline, not one "
        "shared assumption",
    ] + _GENERIC_VERIFICATION,
}

_GENERIC = {
    "discipline": "unknown",
    "standards": [],
    "native_system_hints": [],
    "check_family_patterns": [
        _design_basis("task-stated inputs and their sources"),
        _capacity_per_scenario("per-scenario demand"),
        _agreement(),
    ],
    "independent_method_pairs": [
        [
            "independent hand calculation from the stated method",
            "independent software or spreadsheet re-analysis from the "
            "ledger",
        ],
    ],
    "verification_patterns": list(_GENERIC_VERIFICATION),
}

_PLAYBOOKS = {
    "structural": _STRUCTURAL,
    "civil": _CIVIL,
    "electrical": _ELECTRICAL,
    "mechanical": _MECHANICAL,
    "mixed": _MIXED,
    "unknown": _GENERIC,
}


def _normalise(discipline):
    if not isinstance(discipline, str):
        return "unknown"
    name = discipline.strip().lower()
    return name if name in _PLAYBOOKS else "unknown"


def get_playbook(discipline):
    """Returns the playbook dict for ``discipline``.

    Never raises: any unrecognised name (or non-string) returns the
    generic playbook. The returned dict is a copy; mutating it does
    not change the module's playbooks.
    """
    return copy.deepcopy(_PLAYBOOKS[_normalise(discipline)])


def family_patterns(discipline):
    """Returns the check-family patterns for ``discipline``."""
    return get_playbook(discipline)["check_family_patterns"]


def method_pairs(discipline):
    """Returns the independent-method pairs for ``discipline``."""
    return get_playbook(discipline)["independent_method_pairs"]


def native_system_hints(discipline):
    """Returns the native-unit-system standard markers for ``discipline``."""
    return get_playbook(discipline)["native_system_hints"]
