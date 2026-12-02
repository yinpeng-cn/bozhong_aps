"""Common solver status and hard-constraint result contract."""
from dataclasses import dataclass, field
from typing import Any

SOLVER_STATUSES = {'optimal', 'feasible', 'timeout_with_solution', 'infeasible', 'model_invalid', 'solver_unavailable', 'failed'}

@dataclass
class SolverResult:
    status: str
    solver_status: str | None = None
    objective_value: float | None = None
    tasks: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    input_snapshot_id: str | None = None
    rule_version_id: str | None = None
    algorithm_version: str = 'unified-contract-v1'
    duration_ms: int | None = None
    inherited_tooling: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in SOLVER_STATUSES:
            raise ValueError(f'SOLVER_STATUS_INVALID:{self.status}')
