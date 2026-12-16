"""Friendly-name -> FortiFlex parameter mapping, and config create/update from it."""

from __future__ import annotations

import pytest

from pyfortiflex import (
    FlexError,
    build_parameters,
    create_config_for_product,
    describe_product,
    product_spec,
    update_config_values,
)
from pyfortiflex.catalog import product_type_for


def test_fortimanager_parameters_108_to_110_are_named():
    """Ids 108-110 were read back from live FortiManager configs (service package,
    add-ons, FortiAI tokens). They are free values until their full code lists are known."""
    spec = describe_product("FMG")
    by_key = {p["key"]: p for p in spec["parameters"]}
    assert by_key["managed_devices"]["id"] == 30
    assert by_key["adoms"]["required"] is True and by_key["managed_devices"]["required"] is False
    assert by_key["service_package"]["id"] == 108 and by_key["service_package"]["values"] is None
    assert by_key["addons"]["id"] == 109
    assert by_key["fortiai_tokens"]["id"] == 110
    assert build_parameters(
        "FMG",
        {"service_package": "FMGFC247", "addons": "NONE", "fortiai_tokens": 1000000},
    ) == [
        {"id": 108, "value": "FMGFC247"},
        {"id": 109, "value": "NONE"},
        {"id": 110, "value": "1000000"},
    ]


def test_describe_product_lists_codes_without_argument():
    codes = {p["code"]: p["product_type_id"] for p in describe_product()["products"]}
    assert codes == {"FGT": 1, "FGT-ALC": 4, "FMG": 2, "FAZ": 7, "FSR": 10, "SOAR": 10}


def test_describe_product_gives_keys_ids_and_allowed_values():
    spec = describe_product("fsr")
    assert spec["product_type_id"] == 10
    by_key = {p["key"]: p for p in spec["parameters"]}
    assert by_key["service_package"]["id"] == 69
    assert by_key["service_package"]["values"]["FSRE"] == "Enterprise Edition"
    assert by_key["users"]["values"] is None  # free value


@pytest.mark.parametrize(
    ("product", "expected"),
    [("FGT", 1), ("soar", 10), ("10", 10), (7, 7)],
)
def test_product_type_for_codes_and_ids(product, expected):
    assert product_type_for(product) == expected


def test_unknown_product_names_the_options():
    with pytest.raises(FlexError, match="unknown FortiFlex product 'XYZ'.*FSR"):
        product_type_for("XYZ")


def test_product_without_catalog_says_to_use_raw():
    with pytest.raises(FlexError, match="no parameter catalog for productTypeId 99"):
        product_spec(99)


def test_build_parameters_maps_keys_ids_and_values():
    params = build_parameters("FSR", {"service_package": "Enterprise Edition", "users": 5})
    assert params == [{"id": 69, "value": "FSRE"}, {"id": 70, "value": "5"}]


def test_value_accepts_code_case_insensitively_and_label():
    assert build_parameters("FGT", {"service_package": "ent"}) == [{"id": 2, "value": "ENT"}]
    assert build_parameters("FGT", {"service_package": "enterprise"}) == [{"id": 2, "value": "ENT"}]


def test_key_accepts_dashes_and_case():
    assert build_parameters("FGT", {"CPU": 4, "vdoms": 0}) == [
        {"id": 1, "value": "4"},
        {"id": 10, "value": "0"},
    ]
    assert build_parameters("FGT", {"Service-Package": "UTP"}) == [{"id": 2, "value": "UTP"}]


def test_none_values_are_skipped():
    assert build_parameters("FGT", {"cpu": None, "vdoms": 1}) == [{"id": 10, "value": "1"}]


def test_unknown_key_lists_known_keys():
    with pytest.raises(FlexError, match="no parameter 'nope'.*service_package"):
        build_parameters("FSR", {"nope": 1})


def test_bad_coded_value_lists_allowed_codes():
    with pytest.raises(FlexError, match="'GOLD' is not one of: FSRE"):
        build_parameters("FSR", {"service_package": "GOLD"})


def test_multi_select_list_becomes_one_entry_per_value():
    """Same shape FortiFlex reads back for a multi-select (repeated id)."""
    params = build_parameters("FGT", {"fortiguard": ["fgtavdb", "fortiguard dlp"]})
    assert params == [{"id": 43, "value": "FGTAVDB"}, {"id": 43, "value": "FGTDLDB"}]
    alc = build_parameters("FGT-ALC", {"fortiguard": ["IPS", "Advanced Malware Protection"]})
    assert alc == [{"id": 7, "value": "IPS"}, {"id": 7, "value": "AVDB"}]
    with pytest.raises(FlexError, match="'Intrusion' is not one of"):
        build_parameters("FGT", {"fortiguard": ["FGTAVDB", "Intrusion"]})


def test_empty_list_is_refused():
    with pytest.raises(FlexError, match="empty list"):
        build_parameters("FGT", {"fortiguard": []})


def test_raw_entries_are_appended():
    params = build_parameters("FGT", {"cpu": 2}, raw=[{"id": 43, "value": "FGTAVDB"}])
    assert params == [{"id": 1, "value": "2"}, {"id": 43, "value": "FGTAVDB"}]


def test_raw_entry_must_have_id_and_value():
    with pytest.raises(FlexError, match="integer id and value"):
        build_parameters("FGT", raw=[{"value": "2"}])


def test_raw_may_repeat_an_id_for_a_multi_select():
    params = build_parameters(
        "FGT", raw=[{"id": 44, "value": "FGTFAMS"}, {"id": 44, "value": "FGTSOCA"}]
    )
    assert [p["value"] for p in params] == ["FGTFAMS", "FGTSOCA"]


def test_create_config_uses_the_single_program(flex_factory):
    flex = flex_factory(programs=[{"serialNumber": "P9"}])
    cfg = create_config_for_product(flex, "soar-lab", "FSR", {"service_package": "FSRE"})
    body = flex.paths("configs/create")[0]
    assert body == {
        "programSerialNumber": "P9",
        "name": "soar-lab",
        "productTypeId": 10,
        "parameters": [{"id": 69, "value": "FSRE"}],
    }
    assert cfg["name"] == "soar-lab"


def test_create_config_needs_program_serial_when_several(flex_factory):
    flex = flex_factory(programs=[{"serialNumber": "P1"}, {"serialNumber": "P2"}])
    with pytest.raises(FlexError, match="several programs.*P1, P2"):
        create_config_for_product(flex, "x", "FGT")


def test_create_config_refuses_account_with_no_program(flex_factory):
    with pytest.raises(FlexError, match="lists no program"):
        create_config_for_product(flex_factory(programs=[]), "x", "FGT")


def test_create_config_passes_program_and_account(flex_factory):
    flex = flex_factory(programs=[])
    create_config_for_product(flex, "x", "FGT", {"cpu": 2}, program_serial="P5", account_id=77)
    body = flex.paths("configs/create")[0]
    assert body["programSerialNumber"] == "P5"
    assert body["accountId"] == 77


def test_update_merges_onto_existing_parameters(flex_factory):
    existing = {
        "id": 42,
        "name": "fgt-lab",
        "productType": {"id": 1},
        "parameters": [{"id": 1, "value": "2"}, {"id": 10, "value": "0"}],
    }
    flex = flex_factory(configs=[existing])
    cfg = update_config_values(flex, 42, values={"cpu": 4})
    body = flex.paths("configs/update")[0]
    assert body == {
        "id": 42,
        "parameters": [{"id": 10, "value": "0"}, {"id": 1, "value": "4"}],
    }
    assert cfg["parameters"] == body["parameters"]


def test_mapping_value_is_refused():
    with pytest.raises(FlexError, match="not a mapping"):
        build_parameters("FGT", {"cpu": {"x": 1}})


def test_update_replaces_a_multi_select_whole_and_keeps_other_ids(flex_factory):
    existing = {
        "id": 42,
        "name": "alc",
        "productType": {"id": 4},
        "parameters": [
            {"id": 6, "value": "2"},
            {"id": 7, "value": "IPS"},
            {"id": 7, "value": "AVDB"},
        ],
    }
    flex = flex_factory(configs=[existing])
    update_config_values(flex, 42, values={"fortiguard": ["FAIS"]})
    assert flex.paths("configs/update")[0]["parameters"] == [
        {"id": 6, "value": "2"},
        {"id": 7, "value": "FAIS"},
    ]


def test_update_name_only_sends_no_parameters(flex_factory):
    flex = flex_factory(configs=[{"id": 42, "name": "old", "productType": {"id": 1}}])
    update_config_values(flex, "old", name="new")
    assert flex.paths("configs/update")[0] == {"id": 42, "name": "new"}


def test_update_by_name_resolves_then_updates(flex_factory):
    flex = flex_factory(configs=[{"id": 42, "name": "Lab", "productType": {"id": 10}}])
    update_config_values(flex, "lab", values={"users": 3})
    assert flex.paths("configs/update")[0]["parameters"] == [{"id": 70, "value": "3"}]


def test_update_unknown_config_raises(flex_factory):
    with pytest.raises(FlexError, match="config 99 not found"):
        update_config_values(flex_factory(configs=[]), 99, name="x")


def test_update_values_need_a_product_type(flex_factory):
    flex = flex_factory(configs=[{"id": 42, "name": "c"}])
    with pytest.raises(FlexError, match="no productType id"):
        update_config_values(flex, 42, values={"cpu": 2})


def test_fake_client_is_a_real_client(flex_factory):
    """Guard: the fake only replaces post(), so unwrapping and name matching are real."""
    flex = flex_factory(configs=[{"id": 42, "name": "Lab", "productType": {"id": 1}}])
    assert flex.resolve_config_id("lab") == 42
    assert flex.config(42)["name"] == "Lab"
