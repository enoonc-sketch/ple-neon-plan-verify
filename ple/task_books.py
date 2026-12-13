"""Per-task execution manuals (task books) for the PLE harness.

The 29 detailed task books (``task_books/T01..T29``) are method handbooks,
not the official task input packages: their schemas carry placeholder
values (``"STR"`` / ``0.0``) and a few worked-example numbers. They tell the
planner *how* to do a task of this kind (governing equations, code clauses,
pitfalls, acceptance gates). They never supply the task's own inputs.

Wiring
------
The serve protocol's task message carries no task id, only the verbatim
``instruction`` text, so :func:`match_book` fingerprints the instruction
against the 29 official dev-set titles (English + Chinese) and a short
list of distinctive phrases per task. A book is used only on a clear
match; anything ambiguous, or any of the 56 hidden Stage-2 tasks, falls
back to the plain planner with no book attached.

Cost
----
Only the planner sees the book (about 15-18 KB of text per task). The
planner's plan carries the essentials forward, so worker and verifier
do not pay for the full text again.
"""

from __future__ import annotations

import re
from pathlib import Path

_BOOKS_DIR = Path(__file__).resolve().parent.parent / "task_books"

# (official task id, book file, official English title, Chinese title,
#  distinctive phrases likely to appear in the instruction)
BOOKS: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("solar-supplemental-review", "T01_太阳能项目并网补充审查备忘录.md",
     "Supplemental interconnection review memo for a solar project",
     "太阳能项目并网补充审查备忘录",
     ("supplemental review", "supplemental interconnection")),
    ("solar-witness-test-package", "T02_市政太阳能阵列见证测试范围和时间表.md",
     "Witness-test scope and schedule for municipal solar arrays",
     "市政太阳能阵列见证测试范围和时间表",
     ("witness-test", "witness test")),
    ("mv-conveyance-study", "T03_13.8kV厂区配电输送研究.md",
     "Conveyance study for a 13.8 kV site distribution",
     "13.8kV厂区配电输送研究",
     ("conveyance study", "13.8 kv")),
    ("data-hall-device-takeoff", "T04_数据大厅设备清单和带价材料表.md",
     "Device takeoff and priced bill of materials for a data hall",
     "数据大厅设备清单和带价材料表",
     ("device takeoff", "priced bill of materials")),
    ("division-26-specifications", "T05_陆军设施Division26电气规范.md",
     "Division 26 project specifications for an Army facility",
     "陆军设施Division26电气规范",
     ("division 26",)),
    ("pre-application-capacity-response", "T06_馈线容量预申请的回复.md",
     "Response to a pre-application request for feeder capacity",
     "馈线容量预申请的回复",
     ("pre-application", "feeder capacity")),
    ("permission-to-operate-memo", "T07_办公楼光伏系统投运许可备忘录.md",
     "Permission-to-operate memo for an office complex's PV system",
     "办公楼光伏系统投运许可备忘录",
     ("permission-to-operate", "permission to operate")),
    ("backfeed-energization-reply", "T08_社区太阳能场站反送电日期的回复.md",
     "Reply on a community solar site's backfeed energization date",
     "社区太阳能场站反送电日期的回复",
     ("backfeed", "energization date")),
    ("lv-cable-sizing", "T09_低压电缆表_压降与排管载流量.md",
     "Low-voltage wire schedule with voltage drop and duct-bank ampacity",
     "低压电缆表",
     ("wire schedule", "duct-bank", "duct bank")),
    ("foundation-strategy", "T10_六个数据园区建筑基础比选.md",
     "Spread footings or aggregate piers for six data-campus building pads",
     "六个数据园区建筑基础比选",
     ("aggregate piers", "six data-campus")),
    ("landscape-sheet-revision", "T11_行道树修改与景观再报图.md",
     "Street-tree revision worked into a landscape resubmittal",
     "行道树修改与景观再报图",
     ("street-tree", "street tree", "landscape resubmittal")),
    ("data-center-site-model", "T12_数据中心场地设计IFC模型.md",
     "Feasible data-center site design as an IFC model",
     "数据中心场地设计IFC模型",
     ("ifc model", "data-center site")),
    ("engineers-estimate-check", "T13_债券谈判前核对工程师估算.md",
     "Engineer's estimate checked before a bond conversation",
     "债券谈判前核对工程师估算",
     ("engineer's estimate", "bond conversation")),
    ("footing-settlement-verification", "T14_粘土上扩展基础沉降验证.md",
     "Settlement verification of a building block's spread footings on clay",
     "粘土上扩展基础沉降验证",
     ("settlement verification", "spread footings on clay")),
    ("frame-extension-method", "T15_已占用楼层加建框架施工方法包.md",
     "Method package for a frame extension over an occupied floor",
     "已占用楼层加建框架施工方法包",
     ("frame extension", "occupied floor")),
    ("fill-compaction-acceptance", "T16_地坪填土压实试验验收.md",
     "Acceptance of slab-on-grade fill compaction testing",
     "地坪填土压实试验验收",
     ("fill compaction", "slab-on-grade")),
    ("shoring-design-verification", "T17_开挖前核对修改后的支护设计.md",
     "Verification of a revised shoring design ahead of an excavation",
     "开挖前核对修改后的支护设计",
     ("shoring design", "ahead of an excavation")),
    ("emergency-spillway-check", "T18_审查意见背后的应急溢洪道核对.md",
     "Emergency spillway check behind a plan-check comment",
     "审查意见背后的应急溢洪道核对",
     ("emergency spillway", "plan-check comment")),
    ("data-hall-mep-routing", "T19_数据大厅无碰撞MEP管线路由.md",
     "Clash-free MEP routing through a data hall",
     "数据大厅无碰撞MEP管线路由",
     ("clash-free mep routing through a data hall",)),
    ("fire-test-validation-memo", "T20_耐火模拟对照试验验证备忘录.md",
     "Validation memo for a fire-resistance simulation against its test",
     "耐火模拟对照试验验证备忘录",
     ("fire-resistance simulation", "validation memo for a fire")),
    ("data-hall-mep-routing-offset", "T21_错开结构网格数据大厅MEP路由.md",
     "Clash-free MEP routing through a data hall on an offset structural grid",
     "错开结构网格数据大厅MEP路由",
     ("offset structural grid", "on an offset structural grid",
      "structural grid")),
    ("fire-solve-convergence", "T22_不收敛火灾模拟求解排障.md",
     "Disposition of a non-converging fire-simulation solve",
     "不收敛火灾模拟求解排障",
     ("non-converging fire", "non-converging")),
    ("les-mesh-resolution", "T23_LES火灾算例网格尺寸依据.md",
     "Mesh-resolution basis for an LES fire case",
     "LES火灾算例网格尺寸依据",
     ("mesh-resolution", "les fire")),
    ("heat-rejection-life-cycle-cost", "T24_冷凝水散热更换全寿命成本.md",
     "Life-cycle cost of a condenser-water heat rejection replacement",
     "冷凝水散热更换全寿命成本",
     ("condenser-water heat rejection", "heat rejection replacement")),
    ("cooling-water-flush-plan", "T25_数据大厅工艺冷水冲洗与钝化方案.md",
     "Flushing and passivation of a data hall's process cooling water",
     "数据大厅工艺冷水冲洗和钝化方案",
     ("flushing and passivation", "process cooling water")),
    ("eor-review-corrections", "T26_按注册工程师审查意见改两个投标包.md",
     "Issue an engineer-of-record review's corrections to two bid packages",
     "按注册工程师审查意见改两个投标包",
     ("engineer-of-record", "two bid packages")),
    ("wind-diaphragm-shear", "T27_风荷载下屋面隔板剪力和剪力墙荷载.md",
     "Roof diaphragm shears and shear-wall loads for wind",
     "风荷载下屋面隔板剪力和剪力墙荷载",
     ("diaphragm shears and shear-wall loads for wind", "shear-wall loads for wind")),
    ("seismic-diaphragm-shear", "T28_地震下隔板剪力和剪力墙荷载.md",
     "Seismic diaphragm shears and shear-wall loads",
     "地震下隔板剪力和剪力墙荷载",
     ("seismic diaphragm",)),
    ("roof-deck-design", "T29_屋面钢板设计_重力与侧向荷载.md",
     "Roof deck design for gravity and lateral loads",
     "屋面钢板设计",
     ("roof deck design", "gravity and lateral loads")),
)

# A book is used only on a clear match: at least a title hit or three
# distinctive phrases, and a lead of 3 points over the runner-up. A miss
# or a tie falls back to the plain planner (safe for hidden tasks).
_MIN_SCORE = 9
_MIN_MARGIN = 3
_TITLE_POINTS = 20
_PHRASE_POINTS = 3

# The guard that travels with every injected book. The books' numbers are
# templates/examples; the task's own files are the only source of inputs.
GUARD = (
    "GUARD — the task book below is a HOW-TO manual, not the task's data. "
    "Its schemas carry placeholder values and worked-example numbers. "
    "Never copy a number, dimension, load, or date from the book into a "
    "deliverable. Every quantity must come from the task's own files; "
    "where the book and the task files disagree, the task files win."
)

_cache: dict[str, str] = {}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def load_book(task_id: str) -> str | None:
    """Returns the book text for ``task_id``, or ``None`` if unreadable."""
    if task_id in _cache:
        return _cache[task_id]
    text = None
    for tid, filename, *_ in BOOKS:
        if tid == task_id:
            try:
                text = (_BOOKS_DIR / filename).read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                text = None
            break
    if text:
        _cache[task_id] = text
    return text


def match_book(instruction: str) -> tuple[str | None, str | None]:
    """Matches ``instruction`` to one of the 29 books.

    Returns ``(task_id, book_text)`` on a clear match, else ``(None, None)``.
    Never raises: any failure means "no book", and the plain planner runs.
    """
    try:
        hay = _norm(instruction)
        if not hay:
            return None, None
        scored: list[tuple[int, str]] = []
        for task_id, _fn, title_en, title_zh, phrases in BOOKS:
            score = 0
            if _norm(title_en) in hay:
                score += _TITLE_POINTS
            if title_zh in (instruction or ""):
                score += _TITLE_POINTS
            for phrase in phrases:
                if _norm(phrase) in hay:
                    score += _PHRASE_POINTS
            scored.append((score, task_id))
        scored.sort(reverse=True)
        best, second = scored[0], scored[1]
        if best[0] < _MIN_SCORE or best[0] - second[0] < _MIN_MARGIN:
            return None, None
        return best[1], load_book(best[1])
    except Exception:
        return None, None
