"""Read-only serialization of the requirements frozen on a UT batch."""
from app.models import UtBatch


def test_batch_serializes_frozen_test_requirements_without_current_settings():
    policy = {"version": "1", "boundary_adjacent": False, "c1": True, "mcdc": False,
              "arithmetic": True, "combination_group": False}
    batch = UtBatch(constraints={"effective_test_policy": policy, "test_policy_sha256": "frozen-hash",
                                 "test_rules_ref": "universal-test-rules@1", "revision_rules": ["bulky"]},
                    config_snapshot={"manifest_path": "old-manifest.json"})
    data = batch.to_dict()
    assert data["constraints"] == {"effective_test_policy": policy, "test_policy_sha256": "frozen-hash",
                                   "test_rules_ref": "universal-test-rules@1"}
    assert "config_snapshot" not in data


def test_batch_serializes_frozen_v2_split_test_requirements():
    policy = {"version": "2", "equality_adjacent": True, "relational_adjacent": "opposite_truth",
              "switch_adjacent": False, "assignment_adjacent": True, "c1": True, "mcdc": True,
              "arithmetic": True, "elseif_priority": True, "combination_group": False}
    batch = UtBatch(constraints={"effective_test_policy": policy, "test_policy_sha256": "v2-hash",
                                 "test_rules_ref": "universal-test-rules@2", "revision_rules": ["bulky"]})
    data = batch.to_dict()
    assert data["constraints"] == {"effective_test_policy": policy, "test_policy_sha256": "v2-hash",
                                   "test_rules_ref": "universal-test-rules@2"}


def test_batch_without_frozen_requirements_does_not_invent_switches():
    assert UtBatch().to_dict()["constraints"] == {}


def test_batch_serializes_complete_rules_snapshot_without_defaulting_missing_sections():
    rules = {
        "id": "universal-test-rules", "version": "2", "status": "versioned",
        "execution_contract": {"version": "1", "const_volatile_single_invocation_stable": False},
        "coverage": {"branch_outcome": True, "elseif_priority": False},
        "condition_policy": {"logical_connectives": ["&&", "||"], "condition_outcome": True},
        "boundary_policy": {"typed": True, "relational_neighbor_mode": "opposite_truth"},
        "switch_policy": {"preserve_cases": True, "include_default": True, "include_case_neighbors": False},
        "loop_policy": {"iteration_count": True, "boundary_state": True},
        "array_policy": {"comparison_classes": {"table_array": {"index_coverage": "all"}}},
        "stub_policy": {"external_calls_are_environment": True, "call_count": True},
        "ordering_policy": {"deterministic": True, "case_order": "source"},
        "input_witness_policy": {"free_copy_sources": "descending", "fixed_obligations_first": True},
    }
    batch = UtBatch(constraints={"test_rules": rules, "test_rules_ref": "universal-test-rules@2",
                                 "revision_rules": ["excluded"]})
    assert batch.to_dict()["constraints"] == {"test_rules": rules, "test_rules_ref": "universal-test-rules@2"}
    partial = UtBatch(constraints={"test_rules": {"boundary_policy": rules["boundary_policy"]}})
    assert partial.to_dict()["constraints"] == {"test_rules": {"boundary_policy": rules["boundary_policy"]}}


def test_batch_frozen_before_baseline_removal_does_not_republish_the_baseline():
    batch = UtBatch(constraints={"baseline": {"id": "locked", "version": "2"},
                                 "coverage_policy": {"mcdc": True}, "test_rules_ref": "locked@2"})
    data = batch.to_dict()["constraints"]
    assert data == {"coverage_policy": {"mcdc": True}, "test_rules_ref": "locked@2"}


def test_config_conflict_is_excluded_from_machine_row_work_even_if_model_claims_it():
    from app.services.ut_pipeline.pipeline import gap_status, next_state

    conflict = {"obligation_id": "M", "gap_class": "MISSING_CASE",
                "requirement": {"configuration_status": "NEEDS_REVIEW"}}
    check = {"verdict": "PASS", "completeness": {"unresolved": [conflict], "unresolved_count": 1}, "issues": []}
    status = gap_status(check, [{"claimed": ["M"]}])
    assert status["missing"] == 0 and status["open"] == []
    state, reason, code = next_state(check, "GENERATOR", 0, 5, status)
    assert state == "needs_human" and code == "CONFIGURATION_CONFLICT"
    assert "配置冲突" in reason
