"""Domain sandboxes sharing one scoring interface (BaseSandbox / SandboxEvaluation)."""

from agent_bench.sandboxes.acme.sandbox import AcmeSandbox
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.sandboxes.finance import FinanceSandbox
from agent_bench.sandboxes.security import SecuritySandbox
from agent_bench.sandboxes.software import SoftwareSandbox

__all__ = [
    "AcmeSandbox",
    "BaseSandbox",
    "FinanceSandbox",
    "SandboxEvaluation",
    "SecuritySandbox",
    "SoftwareSandbox",
]
