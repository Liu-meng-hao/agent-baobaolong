"""P2：制度检索与引用。

验收锚点
--------
1. 问「合格率」能命中 KN-01 的现行条款，并给出可引用的出处；
2. **停用版默认不出现**（KN-01 v1 与 v2 条款号相同，混用就是错口径）；
3. 主管专用制度（KN-04）管理人员查不到，主管查得到；
4. 检索走标准库解析 docx，不引入新依赖（离线现场可用）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PACK_DIR = ROOT / "packs" / "wx"


@pytest.fixture(scope="module")
def pack():
    from data.pack import PackSpec

    return PackSpec.load(PACK_DIR)


@pytest.fixture(scope="module")
def kb(pack):
    from data.knowledge import load

    return load(pack, refresh=True)


def test_five_documents_are_indexed(kb):
    doc_ids = {c.doc_id for c in kb.clauses}
    assert {"KN-01", "KN-02", "KN-03", "KN-04"} <= doc_ids
    assert len(kb.clauses) >= 15
    assert not kb.warnings


def test_search_returns_citable_current_clause(kb):
    hits = kb.search("合格率怎么算")
    assert hits
    clause, _score = hits[0]
    assert clause.doc_id == "KN-01"
    assert clause.status == "current"
    assert "合格率" in clause.text
    # 出处要能直接引用：文档号 + 版本 + 条款号
    assert "KN-01" in clause.cite() and "§" in clause.cite()
    assert clause.key.startswith("KN-01.")


def test_historical_version_is_excluded_by_default(kb):
    now = [c for c, _ in kb.search("计划完成率", top_k=10)]
    assert now and all(c.status == "current" for c in now)

    with_old = [c for c, _ in kb.search("计划完成率", top_k=20, include_historical=True)]
    old = [c for c in with_old if c.status == "historical"]
    assert old, "显式要求时停用版应可回查"
    assert all(c.status_label == "已停用" for c in old)
    # 停用版与现行版条款号相同，键必须区分，否则引用会指错原文
    assert old[0].key != "KN-01.1.2" and "(v1)" in old[0].key


def test_lead_only_document_is_scoped(kb):
    public = kb.search("留档", top_k=10, audiences={"public"})
    assert all(c.doc_id != "KN-04" for c, _ in public)

    lead = kb.search("留档", top_k=10, audiences={"public", "lead"})
    assert any(c.doc_id == "KN-04" for c, _ in lead)


def test_get_by_key(kb):
    clause = kb.get("KN-01.1.2")
    assert clause is not None
    assert clause.heading and clause.text
    assert kb.get("KN-99.9") is None


def test_tools_respect_policy(pack):
    from semantic.policy import build_guest_role, build_role
    from tools.knowledge import build_knowledge_tools

    class Ctx:
        pass

    ctx = Ctx()
    ctx.pack = pack

    manager = build_role(pack, "manager")
    tools = {t.name: t for t in build_knowledge_tools(ctx, manager)}
    assert set(tools) == {"policy_search", "policy_get", "policy_list"}

    found = tools["policy_search"].invoke({"query": "合格率"})
    assert found["count"] >= 1 and "cite" in found["clauses"][0]

    # 管理人员看不到主管专用制度
    lead = tools["policy_search"].invoke({"query": "留档", "top_k": 10})
    assert all(not c["key"].startswith("KN-04") for c in lead["clauses"])

    # 无 policy.read 的身份：即使拿到工具，调用也被拒
    guest = build_guest_role()
    guest_tools = {t.name: t for t in build_knowledge_tools(ctx, guest)}
    denied = guest_tools["policy_search"].invoke({"query": "合格率"})
    assert denied["kind"] == "permission_denied"
