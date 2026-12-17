"""Contract tests for the complete tool-enabled SILS Skill suite and safety invariants."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / ".claude/skills"

WORKFLOW_SKILL = SKILLS_DIR / "sils-workflow/SKILL.md"
WORKFLOW_PLAYBOOK = SKILLS_DIR / "sils-workflow/references/tool-driven-workflow.md"
STEP_PATTERNS = SKILLS_DIR / "sils-workflow/references/silver-step-patterns.md"
DRAFT_SKILL = SKILLS_DIR / "sils-procedure-draft/SKILL.md"
MATRIX_SKILL = SKILLS_DIR / "sils-test-matrix/SKILL.md"
SHARED_LIB_SKILL = SKILLS_DIR / "sils-shared-lib/SKILL.md"
FAILURE_TRIAGE_SKILL = SKILLS_DIR / "sils-failure-triage/SKILL.md"
SILVER_CLI_SKILL = SKILLS_DIR / "silver-cli/SKILL.md"


def test_tool_enabled_sils_skills_encode_core_engineering_invariants():
    all_artifacts = (
        WORKFLOW_SKILL,
        WORKFLOW_PLAYBOOK,
        STEP_PATTERNS,
        DRAFT_SKILL,
        MATRIX_SKILL,
        SHARED_LIB_SKILL,
        FAILURE_TRIAGE_SKILL,
        SILVER_CLI_SKILL,
    )
    for path in all_artifacts:
        assert path.is_file(), f"missing skill artifact: {path}"

    skill_text = WORKFLOW_SKILL.read_text(encoding="utf-8")
    playbook_text = WORKFLOW_PLAYBOOK.read_text(encoding="utf-8")
    patterns_text = STEP_PATTERNS.read_text(encoding="utf-8")
    draft_text = DRAFT_SKILL.read_text(encoding="utf-8")
    matrix_text = MATRIX_SKILL.read_text(encoding="utf-8")
    shared_text = SHARED_LIB_SKILL.read_text(encoding="utf-8")
    failure_text = FAILURE_TRIAGE_SKILL.read_text(encoding="utf-8")
    cli_text = SILVER_CLI_SKILL.read_text(encoding="utf-8")

    # Authorizes full local tool use on company-local Qwen without zero-tool stripping.
    assert "local-qwen/qwen3.8-flash-next-iq3_s" in skill_text
    assert "full local tools enabled" in skill_text
    assert "zero cloud fallback" in skill_text

    # Workspace acquisition modes (local-first + platform source pull/upload) & strict boundaries.
    for token in (
        "Mode A (Local Codebase First)",
        "Mode B (Platform Source Sync)",
        "silver-cli source pull",
        "silver-cli source upload",
        "product_src",
        "test_env",
        "specifications",
        "platform",
        "copiedProduct/",
    ):
        assert token in skill_text

    # Core engineering invariants, triage buckets, and wave execution protocol.
    for phrase in (
        "Independent Oracles Only",
        "Shared Backbone First",
        "No Degenerate Shell Procedures",
        "4-way symbol parity",
        "409 COLLAB_ACTIVE",
        "ready_now",
        "needs_test_env",
        "duplicate",
        "out_of_scope",
        "triage_plan.json",
        "wave_ledger.json",
        "Grade A",
        "Grade B",
        "Grade C",
        "live_case_run=False",
        "silver-cli",
    ):
        assert phrase in skill_text or phrase.replace("silver-cli", "silver_cli") in skill_text

    # Playbook & step-pattern references cover both acquisition modes and real execution details.
    for token in (
        "items.add_pool_entry",
        "items.create_item",
        "task run",
        "VERSION_CONFLICT",
        "source pull",
        "source upload",
        "triage_plan.json",
        "wave_ledger.json",
    ):
        assert token in playbook_text
    for token in ("input_signals", "expected_signals", "isinit=True", "lib_para", "維持", "jdgrslt"):
        assert token in patterns_text

    # Companion skills are reconciled cleanly with primary tool-enabled workflow & optional offline CLI.
    assert "Tool-Enabled Pi + Local Model" in draft_text
    assert "Optional Offline Packet Mode" in draft_text
    assert "silver-step-patterns.md" in draft_text
    assert len(draft_text.encode("utf-8")) < 4096

    for bucket in ("ready_now", "needs_test_env", "duplicate", "out_of_scope"):
        assert bucket in matrix_text
    assert "Optional Offline Matrix CLI Mode" in matrix_text

    assert "Primary Mode: Tool-Enabled Shared Backbone" in shared_text
    assert "Optional Offline Exact-Block Extractor Mode" in shared_text

    assert "Primary Mode: Tool-Enabled 3-Way Attribution" in failure_text
    assert "Optional Offline Structured Diagnosis CLI Mode" in failure_text

    for cmd in ("model upload", "source list", "source pull", "source upload", "source read", "source search"):
        assert cmd in cli_text


def test_sils_skills_contain_no_proprietary_names_or_tokens():
    forbidden = re.compile(r"slv_[A-Za-z0-9_-]{12,}|[A-Z]{3,}-R\d+-\d+|C:\\[A-Za-z0-9_.-]+")
    for path in SKILLS_DIR.rglob("*"):
        if not path.is_file() or path.suffix not in {".md", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8")
        assert not forbidden.search(text), f"forbidden marker in {path}"
