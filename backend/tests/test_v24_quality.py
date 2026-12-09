"""v2.4 quality test set (SPEC §35.4): every task's reference solution must score 100 %; a do-nothing model fails."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm.mock import ScriptedChatModel
from quality import runner
from quality.tasks import CATEGORIES, TASKS


def _subst(v, folder: str):
    if isinstance(v, str):
        return v.replace("{dir}", folder)
    if isinstance(v, list):
        return [_subst(x, folder) for x in v]
    if isinstance(v, dict):
        return {k: _subst(x, folder) for k, x in v.items()}
    return v


class ReferenceAgentModel:
    """Feeds each task's reference turns, then its answer, to the real agent."""

    def __init__(self, container, root: Path):
        self.c, self.root = container, root

    def install(self, task):
        folder = str(self.root / task.id)
        script = [[(n, _subst(a, folder)) for n, a in turn] for turn in task.reference] + [task.answer]
        m = ScriptedChatModel(script=script, calls=[])
        self.c.agent.llm_override = lambda: m


def test_task_set_shape():
    assert len(TASKS) >= 50 and len({t.id for t in TASKS}) == len(TASKS)
    assert {t.category for t in TASKS} == set(CATEGORIES)
    for t in TASKS:
        assert t.checks and "{dir}" in t.prompt, t.id


@pytest.fixture
def quality_env(container, tmp_path):
    container.settings.update({"agent": {"plan_mode": "off"}})
    return container, tmp_path / "quality"


def test_reference_solutions_score_100(quality_env, monkeypatch):
    c, root = quality_env
    ref = ReferenceAgentModel(c, root)
    orig = runner.run_task

    def run_with_reference(agent, task, r):
        ref.install(task)
        return orig(agent, task, r)

    monkeypatch.setattr(runner, "run_task", run_with_reference)
    report = runner.run_suite(c.agent, c.settings, model="reference", release="test", workdir=root)
    failed = [(r["id"], [x for x in r["checks"] if not x["ok"]], r["error"]) for r in report["results"] if not r["passed"]]
    assert not failed, json.dumps(failed, indent=1, default=str)[:4000]
    assert report["score"] == 100.0 and report["ran"] == len(TASKS)
    assert all(v["score"] == 100.0 for v in report["categories"].values())
    # the throw-away workspace is no longer approved
    assert str(root.resolve()) not in c.settings.workspace_roots()


def test_do_nothing_model_scores_low_and_report_files(quality_env, tmp_path):
    c, root = quality_env
    m = ScriptedChatModel(script=[], calls=[])  # always answers "Done."
    c.agent.llm_override = lambda: m
    ids = [t.id for t in TASKS if t.category in ("excel", "files")]
    report = runner.run_suite(c.agent, c.settings, ids=ids, model="none", release="test")
    assert report["ran"] == len(ids) and report["score"] < 30
    bad = next(r for r in report["results"] if r["id"] == "xl-clean")
    assert not bad["passed"] and "not created" in bad["checks"][0]["detail"]
    j, h = runner.write_report(report, tmp_path / "out" / "report")
    assert json.loads(j.read_text())["score"] == report["score"]
    assert "Star Desk quality report" in h.read_text() and "Excel" in h.read_text()


def test_model_recommendation_by_ram():
    cat = [{"id": "small", "size_bytes": 1 << 30, "min_ram_gb": 4}, {"id": "mid", "size_bytes": 2 << 30, "min_ram_gb": 8},
           {"id": "big", "size_bytes": 5 << 30, "min_ram_gb": 16}]
    assert runner.recommend(8, cat)["model"]["id"] == "mid"
    assert runner.recommend(32, cat)["model"]["id"] == "big" and "parallel helpers" in runner.recommend(32, cat)["note"]
    low = runner.recommend(2, cat)
    assert low["fits"] is False and low["model"]["id"] == "small"
    assert runner.recommend(16)["model"]["id"]  # the real catalogue
