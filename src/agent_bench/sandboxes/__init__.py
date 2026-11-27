"""Domain sandboxes sharing one scoring interface (BaseSandbox / SandboxEvaluation)."""

from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.sandboxes.finance import FinanceSandbox
from agent_bench.sandboxes.security import SecuritySandbox
from agent_bench.sandboxes.software import SoftwareSandbox

__all__ = [
    "BaseSandbox",
    "FinanceSandbox",
    "SandboxEvaluation",
    "SecuritySandbox",
    "SoftwareSandbox",
]
