import asyncio, sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from ple.engineering.ledger import normalize_ledger_sections, validate_ledger, register_coverage, ledger_summary
from ple.engineering.validators import check_scenarios_complete
from ple.engineering.calc_runner import replay_ledger
from ple.quality.critic_legacy import run_critic
from ple.tools import run_tool
import taskbridge

def drifted():
    return {
      "parameters": [{"name": "p1", "value": 1, "units": "m"}],
      "evidence": {"ev1": {"source": "x"}},
      "calculations": {"c1": {"inputs": ["p1"], "outputs": {"y": 2}},
                       "solver-c2": {"inputs": [], "outputs": {}}},
      "register": {"r1": {"items": ["fam1"], "evidence_ids": ["ev1"], "calc_ids": ["c1"]}},
      "scenarios": {"s1": {}},
      "deliverables": [{"path": "out.md"}],
    }

def test_normalize_dict_sections():
    led = normalize_ledger_sections(drifted())
    assert [c["calc_id"] for c in led["calculations"]] == ["c1", "solver-c2"]
    assert led["calculations"][0].get("calc_id")  # calcs[first].get no KeyError
    assert led["evidence"][0]["evidence_id"] == "ev1"
    assert isinstance(led["parameters"], dict) and "p1" in led["parameters"]
    assert isinstance(led["deliverables"], dict)
    # idempotent
    assert normalize_ledger_sections(led) is led
    assert len(led["calculations"]) == 2

def test_consumers_do_not_crash():
    led = drifted()
    validate_ledger(led); register_coverage(led, [{"key": "fam1"}])
    ledger_summary(led); check_scenarios_complete(drifted())
    assert replay_ledger(drifted(), "/tmp")["results"] == []
    run_critic(drifted(), {}, {})

def test_garbage_sections():
    led = normalize_ledger_sections({"calculations": "nope", "register": 42,
                                     "parameters": "x", "evidence": None})
    assert led["calculations"] == [] and led["register"] == []
    assert led["parameters"] == {}

class Sess:
    workdir = "/tmp"
    async def read_file(self, path): raise FileNotFoundError(path)
    async def exec(self, cmd): raise RuntimeError("boom")

def test_missing_file_tool_degrades():
    fn = {"name": "read_file", "arguments": '{"path": "agent_view.json"}'}
    out = asyncio.run(run_tool(Sess(), fn))
    assert out.startswith("error: FileNotFoundError") and "does not exist" in out

def test_tool_runtime_error_degrades():
    fn = {"name": "bash", "arguments": '{"command": "x"}'}
    out = asyncio.run(run_tool(Sess(), fn))
    assert out.startswith("error: RuntimeError")

class CancelSess:
    workdir = "/tmp"
    async def read_file(self, path): raise taskbridge.Cancelled()

def test_cancelled_still_raises():
    fn = {"name": "read_file", "arguments": '{"path": "x"}'}
    try:
        asyncio.run(run_tool(CancelSess(), fn)); assert False
    except taskbridge.Cancelled:
        pass
