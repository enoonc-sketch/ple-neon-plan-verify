# ple/planner/dag.py
from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum


class NodeStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    SKIPPED = "SKIPPED"


class CycleError(ValueError):
    """Raised when a WorkDAG contains a dependency cycle."""


@dataclass
class WorkNode:
    node_id: str
    title: str
    phase: str  # PLAN | WORK | VERIFY | REPAIR | FINALIZE
    depends_on: list[str] = field(default_factory=list)
    status: NodeStatus = NodeStatus.PENDING
    retries: int = 0
    max_retries: int = 2
    error: str | None = None
    outputs: list[str] = field(default_factory=list)


class WorkDAG:
    """Explicit work-item dependency graph with topological sort, blocked propagation, and replan."""

    def __init__(self, nodes: Iterable[WorkNode] = ()) -> None:
        self._nodes: dict[str, WorkNode] = {}
        for node in nodes:
            self.add_node(node)
        self.validate_acyclic()

    def add_node(self, node: WorkNode) -> None:
        if node.node_id in self._nodes:
            raise ValueError(f"Duplicate node_id: {node.node_id}")
        self._nodes[node.node_id] = node

    def get(self, node_id: str) -> WorkNode:
        return self._nodes[node_id]

    def validate_acyclic(self) -> list[str]:
        """Return topological order via Kahn's algorithm or raise CycleError."""
        in_degree: dict[str, int] = {nid: 0 for nid in self._nodes}
        children: dict[str, list[str]] = {nid: [] for nid in self._nodes}
        for nid, node in self._nodes.items():
            for dep in node.depends_on:
                if dep not in self._nodes:
                    raise KeyError(f"Node {nid} depends on missing node {dep}")
                in_degree[nid] += 1
                children[dep].append(nid)

        q = deque([nid for nid, deg in in_degree.items() if deg == 0])
        order: list[str] = []
        while q:
            cur = q.popleft()
            order.append(cur)
            for nxt in children[cur]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    q.append(nxt)

        if len(order) != len(self._nodes):
            remaining = sorted(set(self._nodes) - set(order))
            raise CycleError(f"Dependency cycle detected involving: {remaining}")
        return order

    def ready_queue(self) -> list[WorkNode]:
        """Return PENDING nodes whose dependencies are all DONE."""
        ready: list[WorkNode] = []
        for nid in self.validate_acyclic():
            node = self._nodes[nid]
            if node.status != NodeStatus.PENDING:
                continue
            if all(self._nodes[dep].status == NodeStatus.DONE for dep in node.depends_on):
                ready.append(node)
        return ready

    def mark_running(self, node_id: str) -> None:
        self._nodes[node_id].status = NodeStatus.RUNNING

    def mark_done(self, node_id: str, outputs: list[str] | None = None) -> None:
        node = self._nodes[node_id]
        node.status = NodeStatus.DONE
        node.error = None
        if outputs:
            node.outputs = list(outputs)

    def mark_failed(self, node_id: str, error: str) -> list[str]:
        """Mark node FAILED (if retries exhausted) and propagate BLOCKED to downstream nodes."""
        node = self._nodes[node_id]
        node.error = error
        if node.retries < node.max_retries:
            node.retries += 1
            node.status = NodeStatus.PENDING
            return []

        node.status = NodeStatus.FAILED
        blocked: list[str] = []
        queue = deque([node_id])
        while queue:
            cur = queue.popleft()
            for nid, candidate in self._nodes.items():
                if cur in candidate.depends_on and candidate.status == NodeStatus.PENDING:
                    candidate.status = NodeStatus.BLOCKED
                    candidate.error = f"Blocked by upstream failure: {cur}"
                    blocked.append(nid)
                    queue.append(nid)
        return blocked

    def inject_repair(
        self,
        repair_node: WorkNode,
        target_verify_node_id: str,
    ) -> None:
        """Insert a REPAIR node before re-running a VERIFY node, unblocking downstream FINALIZE."""
        self.add_node(repair_node)
        verify_node = self._nodes[target_verify_node_id]
        if repair_node.node_id not in verify_node.depends_on:
            verify_node.depends_on.append(repair_node.node_id)
        verify_node.status = NodeStatus.PENDING
        verify_node.error = None
        for node in self._nodes.values():
            if node.status == NodeStatus.BLOCKED:
                node.status = NodeStatus.PENDING
                node.error = None
        self.validate_acyclic()
