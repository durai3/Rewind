"""Tests for Step 3: Seeded Bootstrap 95% CIs and Nemenyi Critical-Difference cliques."""

from __future__ import annotations

import pytest

from agent_bench.analytics.stats import bootstrap_confidence_interval
from agent_bench.missions.auto import (
    Objective,
    Observation,
    analyse,
    compute_nemenyi,
    summarise,
)


def test_bootstrap_confidence_interval_properties() -> None:
    assert bootstrap_confidence_interval([]) == (None, None)
    assert bootstrap_confidence_interval([0.8]) == (None, None)
    assert bootstrap_confidence_interval([0.5, 0.5, 0.5]) == (0.5, 0.5)

    vals = [0.60, 0.65, 0.70, 0.75, 0.80, 0.90]
    lo, hi = bootstrap_confidence_interval(vals, seed=0)
    lo2, hi2 = bootstrap_confidence_interval(vals, seed=0)
    assert lo == lo2 and hi == hi2
    assert lo is not None and hi is not None
    mean = sum(vals) / len(vals)
    assert 0.60 <= lo < mean < hi <= 0.90

    s = summarise(vals)
    assert s.ci95_low == round(lo, 4)
    assert s.ci95_high == round(hi, 4)


def test_compute_nemenyi_average_ranks_critical_difference_and_cliques() -> None:
    # 4 topologies across 10 complete replicate blocks:
    # tree always best (1.0), star closely behind (2.0), chain & mesh far behind (3.5 tied)
    per_rep = {
        "tree": {r: 0.95 for r in range(10)},
        "star": {r: 0.88 for r in range(10)},
        "chain": {r: 0.40 for r in range(10)},
        "mesh": {r: 0.40 for r in range(10)},
    }
    cd = compute_nemenyi(["tree", "star", "chain", "mesh"], per_rep)
    assert cd is not None
    assert cd.blocks == 10
    # Published Demšar (2006) q_0.05(k=4) = 2.569 -> CD = 2.569 * sqrt(4*5/(6*10)) ≈ 1.483
    assert cd.critical_difference == pytest.approx(1.483, abs=0.01)
    assert cd.average_ranks["tree"] == 1.0
    assert cd.average_ranks["star"] == 2.0
    assert cd.average_ranks["chain"] == 3.5
    assert cd.average_ranks["mesh"] == 3.5
    # gap(tree=1.0, star=2.0) = 1.0 <= 1.483 -> clique ['tree', 'star']
    # gap(star=2.0, chain=3.5) = 1.5 > 1.483 -> separated!
    # gap(chain=3.5, mesh=3.5) = 0.0 <= 1.483 -> clique ['chain', 'mesh']
    assert cd.cliques == [["tree", "star"], ["chain", "mesh"]]

    # Analyse wires nemenyi directly when >=3 topologies share >=2 blocks
    obs = {
        t: [
            Observation(replicate=r, accuracy=u, tokens=1000, duration_ms=10, policy_blocks=0)
            for r, u in reps.items()
        ]
        for t, reps in per_rep.items()
    }
    analysis = analyse(obs, Objective(preset="accuracy"))
    assert analysis.nemenyi is not None
    assert [set(c) for c in analysis.nemenyi.cliques] == [{"tree", "star"}, {"chain", "mesh"}]
