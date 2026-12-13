"""Engineering layer (Rev 3.0 section 5.1, module M-07).

- ``ledger``: the structured engineering ledger (EvidenceRef,
  ParameterRecord, CalculationRecord, register rows).
- ``units``: dimensional quantities and native unit systems.
- ``calc_runner``: controlled replay of recorded calculations.
- ``validators``: generic ledger / deliverable consistency checks.
- ``generate``: programmatic deliverable generation from the ledger.
- ``disciplines``: per-discipline playbooks (check-family patterns).

Standard library only, except for optional libraries that
``generate`` degrades without (openpyxl / python-docx / reportlab).
"""

from . import ledger, units

__all__ = ["ledger", "units"]
