"""Contract tests for the tool-enabled SILS Skill guidance and safety invariants."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_SKILL = ROOT / ".claude/skills/sils-workflow/SKILL.md"
WORKFLOW_PLAYBOOK = ROOT / ".claude/skills/sils-workflow/references/tool-driven-workflow.md"
DRAFT_SKILL = ROOT / ".claude/skills/sils-procedure-draft/SKILL.md"


def test_tool_enabled_sils_skills_encode_core_engineering_invariants():
    for path in (WORKFLOW_SKILL, WORKFLOW_PLAYBOOK, DRAFT_SKILL):
        assert path.is_file(), f"missing skill artifact: {path}"

    skill_text = WORKFLOW_SKILL.read_text(encoding="utf-8")
    playbook_text = WORKFLOW_PLAYBOOK.read_text(encoding="utf-8")
    draft_text = DRAFT_SKILL.read_text(encoding="utf-8")

    # Authorizes full local tool use on company-local Qwen without zero-tool stripping.
    assert "local-qwen/qwen3.8-flash-next-iq3_s" in skill_text
    assert "full local tools enabled" in skill_text
    assert "zero cloud fallback" in skill_text

    # Workspace boundaries for product code vs editable test harness vs specs vs platform.
    for token in ("product_src", "test_env", "specifications", "platform", "copiedProduct/"):
        assert token in skill_text

    # Core engineering invariants.
    for phrase in (
        "Independent Oracles Only",
        "Shared Backbone First",
        "No Degenerate Shell Procedures",
        "4-way symbol parity",
        "409 COLLAB_ACTIVE",
        "Grade A",
        "Grade B",
        "Grade C",
        "live_case_run=False",
        "silver_cli",
    ):
        assert phrase in skill_text or phrase.replace("silver_cli", "silver-cli") in skill_text

    # Detailed playbook and draft skill alignment.
    for token in ("items.add_pool_entry", "items.create_item", "task run", "VERSION_CONFLICT"):
        assert token in playbook_text
    assert "Tool-Enabled Pi + Local Model" in draft_text
    assert "Optional Offline Packet Mode" in draft_text
    # Ensure draft SKILL remains compact enough for bounded offline surface-packet/1 prompts.
    assert len(draft_text.encode("utf-8")) < 4096


def test_sils_skills_contain_no_proprietary_names_or_tokens():
    forbidden = re.compile(r"slv_[A-Za-z0-9_-]{12,}|[A-Z]{3,}-R\d+-\d+|C:\\[A-Za-z0-9_.-]+")
    for path in (WORKFLOW_SKILL, WORKFLOW_PLAYBOOK, DRAFT_SKILL):
        text = path.read_text(encoding="utf-8")
        assert not forbidden.search(text), f"forbidden marker in {path}"
