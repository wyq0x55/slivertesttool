"""Installed configuration discovery never selects or mutates project semantics."""

from types import SimpleNamespace

import pytest

from app.services.lanmatrix.errors import ServiceError
from app.services.ut_pipeline import pipeline
from app.services.ut_pipeline.bridge import BridgeError, BridgeSettings, UtAgentBridge


def options():
    return {"contract": "ut-agent.configuration-options/2",
            "pointer_sizes": [{"id": "32", "pointer_size": 4, "label": "32-bit pointer"}],
            "interface_directions": [{
                "id": "out", "direction": "out", "pointee_access_order": "write_only",
                "label": "Output",
            }],
            "build_profiles": [{"id": "typed32", "label": "Typed 32-bit", "pointer_size": 4}],
            "interface_contracts": []}


def test_options_use_the_installed_bridge_without_a_manifest(monkeypatch):
    bridge = UtAgentBridge(BridgeSettings("", "", "", 7, 11, 13))
    calls = []

    def run(args, *, timeout):
        calls.append((args, timeout))
        return {"contract": "ut-agent.bridge/1", "ok": True, "configuration_options": options()}

    monkeypatch.setattr(bridge, "_run", run)
    monkeypatch.setattr(pipeline, "get_bridge", lambda: bridge)
    assert pipeline.manifest_options() == options()
    assert calls == [(["configuration-options"], 7)]


def test_manifest_options_forward_test_requirement_templates_and_rule_catalog(monkeypatch):
    result = options()
    result["test_requirement_templates"] = [{
        "id": "ocs", "label": "OCS",
        "test_policy": {
            "version": "2", "equality_adjacent": True, "relational_adjacent": "both",
            "switch_adjacent": False, "assignment_adjacent": True, "c1": True, "mcdc": True,
            "arithmetic": True, "elseif_priority": False, "combination_group": False,
        },
    }]
    result["universal_test_rules_catalog"] = {
        "contract": "ut-agent.universal-test-rules-catalog/1",
        "rules_ref": "universal-test-rules@2", "version": "2",
        "rules": [{
            "id": "fixed-typed-domain", "rule_id": "psd.0-2.typed-domain",
            "policy_section": "boundary_policy", "category": "fixed", "role": "TEST_CASE",
            "title": "类型域端点", "description": "保留类型域端点。",
            "obligation_kinds": ["input-boundary"], "activation": {"kind": "always"},
        }],
        "rule_id_labels": {"psd.0-2.typed-domain": "类型域边界"},
        "policy_sections": {"ordering_policy": {"deterministic": True}},
    }
    monkeypatch.setattr(pipeline, "get_bridge", lambda: SimpleNamespace(configuration_options=lambda: result))
    assert pipeline.manifest_options() == result


@pytest.mark.parametrize("result", [None, {}, {"contract": "other"},
                                   {**options(), "build_profiles": None},
                                   {**options(), "pointer_sizes": []}])
def test_malformed_discovery_is_a_visible_error_not_a_guessed_default(monkeypatch, result):
    monkeypatch.setattr(pipeline, "get_bridge", lambda: SimpleNamespace(configuration_options=lambda: result))
    with pytest.raises(ServiceError) as error:
        pipeline.manifest_options()
    assert error.value.code == "UT_CONFIGURATION_OPTIONS_UNAVAILABLE"


@pytest.mark.parametrize("value", [None, []])
def test_interface_catalogs_are_optional_for_normal_unit_test_configuration(monkeypatch, value):
    result = options()
    if value is None:
        del result["interface_directions"]
        del result["interface_contracts"]
    else:
        result["interface_directions"] = value
        result["interface_contracts"] = value
    monkeypatch.setattr(pipeline, "get_bridge", lambda: SimpleNamespace(configuration_options=lambda: result))
    assert pipeline.manifest_options() == result


def test_old_or_unavailable_engine_has_an_actionable_error(monkeypatch):
    def unavailable():
        raise BridgeError("configuration-options command unavailable")

    monkeypatch.setattr(pipeline, "get_bridge", lambda: SimpleNamespace(configuration_options=unavailable))
    with pytest.raises(ServiceError) as error:
        pipeline.manifest_options()
    assert error.value.code == "UT_CONFIGURATION_OPTIONS_UNAVAILABLE"
    assert "ut-agent" in str(error.value) and "刷新" in str(error.value)
