"""Skills 测试：渐进披露的两级视图与工具可用性。

核心性质：
1. 清单级视图**不含正文**（否则渐进披露就白做了）；
2. 加载级视图**有正文**；
3. 未知技能报错而不是返回空；
4. 技能工具能正常工作。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from skills.registry import SkillError, load_skills

PACK_DIR = Path("packs/default")


@pytest.fixture(scope="module")
def registry():
    reg = load_skills(PACK_DIR)
    return reg


# ============ 加载与解析 ============


def test_skills_loaded_without_errors(registry):
    assert not registry.errors, f"技能加载有错误：{registry.errors}"
    assert len(registry) >= 3


def test_skill_names(registry):
    assert {"ops_daily_report", "approval_sla_scan", "profit_bridge"} <= set(registry.names)


def test_frontmatter_fields(registry):
    meta = registry.load("profit_bridge")
    assert meta.description
    assert meta.version
    assert meta.allowed_tools


def test_each_skill_has_body(registry):
    for name in registry.names:
        assert registry.load(name).body.strip(), f"{name} 正文为空"


# ============ 渐进披露 ============


def test_summary_excludes_body(registry):
    """清单级视图只能有 name + description。

    这条是渐进披露的命门：如果清单里带了正文，每轮都要付这份 token，
    渐进披露就名存实亡。
    """
    for s in registry.summaries():
        assert set(s.keys()) == {"name", "description"}
        assert len(s["description"]) < 200, "描述过长，说明把正文塞进清单了"


def test_full_contains_body(registry):
    meta = registry.load("ops_daily_report")
    assert "待核实" in meta.full()


def test_prompt_block_lists_names_only(registry):
    block = registry.prompt_block()
    for name in registry.names:
        assert name in block
    # 正文里的标志性长句不应出现在提示块里
    assert "利润变动 = 营收变动 − 成本变动 − 费用变动" not in block


# ============ 错误处理 ============


def test_unknown_skill_raises(registry):
    with pytest.raises(SkillError) as exc:
        registry.load("no_such_skill")
    assert "可用" in str(exc.value)


def test_missing_dir_reports_error(tmp_path):
    reg = load_skills(tmp_path)
    assert reg.errors
    assert len(reg) == 0


def test_bad_frontmatter_reported(tmp_path):
    d = tmp_path / "skills" / "broken"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("没有 frontmatter 的正文", encoding="utf-8")
    reg = load_skills(tmp_path)
    assert reg.errors
    assert len(reg) == 0


# ============ 技能工具 ============


def test_load_skill_tool_returns_body(registry):
    from tools.skills import build_skill_tools

    tools = {t.name: t for t in build_skill_tools(registry)}
    out = tools["load_skill"].invoke({"name": "approval_sla_scan"})
    assert "时限待核实" in out["body"]
    assert out["allowed_tools"]


def test_list_skills_tool_returns_summaries(registry):
    from tools.skills import build_skill_tools

    tools = {t.name: t for t in build_skill_tools(registry)}
    out = tools["list_skills"].invoke({})
    assert len(out["skills"]) == len(registry)
    for s in out["skills"]:
        assert set(s.keys()) == {"name", "description"}


def test_load_skill_tool_handles_unknown(registry):
    from tools.skills import build_skill_tools

    tools = {t.name: t for t in build_skill_tools(registry)}
    out = tools["load_skill"].invoke({"name": "nope"})
    assert "error" in out
    assert out["available"]