"""The six interaction topologies. Importing this package registers them with TopologyFactory."""

from agent_bench.topologies.base import (
    BROADCAST,
    USER,
    BaseTopology,
    RunContext,
    RunResult,
    TopologyFactory,
)
from agent_bench.topologies.blackboard import (
    BLACKBOARD,
    BlackboardState,
    BlackboardTopology,
    BoardEntry,
)
from agent_bench.topologies.chain import ChainTopology
from agent_bench.topologies.debate import DebateTopology
from agent_bench.topologies.mesh import BusMessage, MeshTopology, MessageBus
from agent_bench.topologies.star import StarTopology
from agent_bench.topologies.tree import HierarchicalTopology, TreeTopology

__all__ = [
    "BLACKBOARD",
    "BROADCAST",
    "USER",
    "BaseTopology",
    "BlackboardState",
    "BlackboardTopology",
    "BoardEntry",
    "BusMessage",
    "ChainTopology",
    "DebateTopology",
    "HierarchicalTopology",
    "MeshTopology",
    "MessageBus",
    "RunContext",
    "RunResult",
    "StarTopology",
    "TopologyFactory",
    "TreeTopology",
]
