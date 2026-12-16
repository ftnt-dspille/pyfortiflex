"""Token-by-alias flow and the per-item bulk operations, against the in-memory FortiFlex."""

from __future__ import annotations

import pytest

from pyfortiflex import (
    FlexError,
    config_aliases,
    create_vm_entitlements_bulk,
    reactivate_entitlements_bulk,
    regenerate_tokens_bulk,
    stop_entitlements_bulk,
    token_for_alias,
)
from pyfortiflex.tokens import alias_config_id

ENV = {
    "FORTIFLEX_CONFIG_SOAR_ENT": "12",
    "FORTIFLEX_CONFIG_FGT": "13",
    "FORTIFLEX_CONFIG_FGT_ENT_AMP": "14",
    "FORTIFLEX_CONFIG_FAZ": "not-a-number",
    "FORTIFLEX_USER": "x",
}


def test_aliases_come_from_env_with_normalised_names():
    assert config_aliases(ENV) == {"soar-ent": 12, "fgt": 13, "fgt-ent-amp": 14}


def test_unknown_alias_lists_the_known_ones():
    with pytest.raises(FlexError, match="unknown FortiFlex token alias 'fmg'.*fgt, fgt-ent-amp"):
        alias_config_id("fmg", ENV)


def test_alias_resolution_ignores_case_and_underscores():
    assert alias_config_id("SOAR_ENT", ENV) == 12


def _entitlement(serial, config_id=13, description="", status="ACTIVE"):
    return {
        "serialNumber": serial,
        "configId": config_id,
        "description": description,
        "status": status,
        "tokenStatus": "NOTUSED",
    }


def test_token_without_tag_creates_and_uses_creation_token(flex_factory):
    flex = flex_factory()
    result = token_for_alias(flex, "fgt", environ=ENV)
    assert result.created is True
    assert result.config_id == 13
    assert result.token == f"NEW-{result.serial_number}"
    assert flex.paths("entitlements/vm/token") == []  # no regenerate needed
    assert flex.paths("entitlements/vm/create")[0]["configId"] == 13


def test_token_regenerates_when_create_returns_none(flex_factory):
    flex = flex_factory(create_returns_token=False)
    result = token_for_alias(flex, "fgt", environ=ENV)
    assert result.token == f"TOK-{result.serial_number}"
    assert len(flex.paths("entitlements/vm/token")) == 1


def test_tag_reuses_exact_match_and_regenerates_without_buying(flex_factory):
    flex = flex_factory(entitlements=[_entitlement("SN-A", description="soar-801 node1")])
    result = token_for_alias(flex, "fgt", tag="soar-801 node1", environ=ENV)
    assert result.created is False
    assert result.serial_number == "SN-A"
    assert result.token == "TOK-SN-A"
    assert flex.paths("entitlements/vm/create") == []


def test_tag_matches_the_dated_form_the_old_script_wrote(flex_factory):
    flex = flex_factory(entitlements=[_entitlement("SN-B", description="fgt-lab (2026-12-15)")])
    result = token_for_alias(flex, "fgt", tag="fgt-lab", environ=ENV)
    assert result.serial_number == "SN-B" and result.created is False


def test_tag_does_not_match_a_longer_description(flex_factory):
    """A tag must not regenerate a serial that merely contains it."""
    flex = flex_factory(entitlements=[_entitlement("SN-C", description="fgt-lab-2")])
    result = token_for_alias(flex, "fgt", tag="fgt-lab", environ=ENV)
    assert result.created is True and result.serial_number != "SN-C"


def test_stopped_entitlement_is_never_reused(flex_factory):
    flex = flex_factory(entitlements=[_entitlement("SN-D", description="t", status="STOPPED")])
    result = token_for_alias(flex, "fgt", tag="t", environ=ENV)
    assert result.created is True
    assert flex.paths("entitlements/vm/token") == []


def test_other_configs_are_ignored_for_tag_matches(flex_factory):
    flex = flex_factory(entitlements=[_entitlement("SN-E", config_id=99, description="t")])
    result = token_for_alias(flex, "fgt", tag="t", environ=ENV)
    assert result.created is True


def test_create_with_no_entitlement_raises(flex_factory):
    flex = flex_factory()
    flex.post = lambda path, payload=None: {"status": 0, "entitlements": []}  # type: ignore[method-assign]
    with pytest.raises(FlexError, match="created no entitlement"):
        token_for_alias(flex, "fgt", environ=ENV)


def test_bulk_create_reports_each_spec_and_keeps_going(flex_factory):
    flex = flex_factory(configs=[{"id": 77, "name": "SOAR Lab", "productType": {"id": 10}}])
    report = create_vm_entitlements_bulk(
        flex,
        [
            {"alias": "soar-ent", "count": 2, "description": "batch"},
            {"config": "soar lab"},
            {"alias": "nope"},
            {"count": 1},
            {"config": "missing-config", "count": 1},
            {"config": 14, "count": 0},
        ],
        environ=ENV,
    )
    assert report.succeeded == 2
    assert report.failed == 4
    assert len(report.results[0].value) == 2
    assert report.results[0].value[0]["description"] == "batch"
    assert "unknown FortiFlex token alias" in report.results[2].error
    assert "needs an 'alias' or a 'config'" in report.results[3].error
    assert "not found" in report.results[4].error
    assert "count must be at least 1" in report.results[5].error


def test_bulk_create_resolves_names_with_one_configs_sweep(flex_factory):
    flex = flex_factory(
        configs=[
            {"id": 77, "name": "A", "productType": {"id": 10}},
            {"id": 78, "name": "B", "productType": {"id": 10}},
        ]
    )
    report = create_vm_entitlements_bulk(flex, [{"config": "A"}, {"config": "B"}, {"config": 9}])
    assert report.succeeded == 3
    assert len(flex.paths("configs/list")) == 1
    assert [b["configId"] for b in flex.paths("entitlements/vm/create")] == [77, 78, 9]


def test_bulk_create_passes_optional_fields(flex_factory):
    flex = flex_factory()
    create_vm_entitlements_bulk(
        flex,
        [{"alias": "fgt", "end_date": "2027-01-01", "folder_path": "Lab"}],
        environ=ENV,
    )
    body = flex.paths("entitlements/vm/create")[0]
    assert body["endDate"] == "2027-01-01"
    assert body["folderPath"] == "Lab"


def test_bulk_create_spec_with_no_description_omits_it(flex_factory):
    flex = flex_factory()
    create_vm_entitlements_bulk(flex, [{"alias": "fgt"}], environ=ENV)
    assert flex.paths("entitlements/vm/create")[0]["description"] == ""


def test_bulk_stop_partial_failure_is_reported(flex_factory):
    flex = flex_factory(
        entitlements=[_entitlement("SN1"), _entitlement("SN2")],
        failing_serials={"SN2"},
    )
    report = stop_entitlements_bulk(flex, ["SN1", "SN2", " SN1 ", ""])
    assert [r.item for r in report.results] == ["SN1", "SN2", ""]
    assert report.results[0].ok and report.results[0].value[0]["status"] == "STOPPED"
    assert not report.results[1].ok and "no such serial" in report.results[1].error
    assert report.results[2].error == "empty serial number"
    assert report.as_dict()["failed"] == 2


def test_bulk_reactivate_sets_active(flex_factory):
    flex = flex_factory(entitlements=[_entitlement("SN1", status="STOPPED")])
    report = reactivate_entitlements_bulk(flex, ["SN1"])
    assert report.succeeded == 1
    assert report.results[0].value[0]["status"] == "ACTIVE"


def test_bulk_regenerate_returns_tokens_per_serial(flex_factory):
    flex = flex_factory(entitlements=[_entitlement("SN1"), _entitlement("SN2")])
    report = regenerate_tokens_bulk(flex, ["SN1", "SN2"])
    assert report.as_dict()["results"] == [
        {"item": "SN1", "ok": True, "value": "TOK-SN1"},
        {"item": "SN2", "ok": True, "value": "TOK-SN2"},
    ]


def test_bulk_failure_is_a_report_not_an_exception(flex_factory):
    flex = flex_factory(failing_serials={"BAD"})
    report = regenerate_tokens_bulk(flex, ["BAD"])
    assert report.failed == 1 and report.succeeded == 0
    assert report.as_dict()["results"][0]["error"].startswith("FortiFlex entitlements/vm/token")
