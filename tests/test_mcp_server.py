"""The MCP server: tool surface, annotations, and tool results, against the in-memory FortiFlex."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("mcp.server.fastmcp")

from mcp.server.fastmcp.exceptions import ToolError

from pyfortiflex import FlexError
from pyfortiflex.mcp_server import build_server

EXPECTED = {
    "fortiflex_list_programs": "read",
    "fortiflex_list_configs": "read",
    "fortiflex_get_config": "read",
    "fortiflex_describe_product": "read",
    "fortiflex_list_token_aliases": "read",
    "fortiflex_list_entitlements": "read",
    "fortiflex_points_usage": "read",
    "fortiflex_create_config": "write",
    "fortiflex_update_config": "write",
    "fortiflex_create_vm_entitlements": "destructive",
    "fortiflex_bulk_create_vm_entitlements": "destructive",
    "fortiflex_get_token": "destructive",
    "fortiflex_stop_entitlements": "destructive",
    "fortiflex_reactivate_entitlements": "write",
    "fortiflex_regenerate_tokens": "destructive",
}


@pytest.fixture
def server(flex_factory, monkeypatch):
    monkeypatch.setenv("FORTIFLEX_CONFIG_FGT", "13")
    flex = flex_factory(
        configs=[{"id": 13, "name": "fgt-lab", "productType": {"id": 1}, "status": "ACTIVE"}],
        entitlements=[
            {"serialNumber": "SN1", "configId": 13, "status": "ACTIVE", "description": ""}
        ],
    )
    return build_server(lambda: flex), flex


def call(mcp, name: str, args: dict[str, Any] | None = None) -> Any:
    """The structured result of a tool call (FastMCP wraps lists as {"result": ...})."""
    _, structured = asyncio.run(mcp.call_tool(name, args or {}))
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    return structured


def test_tool_surface_and_annotations(server):
    mcp, _ = server
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert set(tools) == set(EXPECTED)
    for name, kind in EXPECTED.items():
        ann = tools[name].annotations
        assert ann is not None, name
        assert ann.readOnlyHint is (kind == "read"), name
        if kind == "destructive":
            assert ann.destructiveHint is True, name
        if kind == "read":
            assert ann.destructiveHint is None, name


def test_no_tool_takes_a_confirm_argument(server):
    mcp, _ = server
    for tool in asyncio.run(mcp.list_tools()):
        assert "confirm" not in (tool.inputSchema.get("properties") or {}), tool.name


def test_every_destructive_or_spending_tool_says_so(server):
    mcp, _ = server
    for tool in asyncio.run(mcp.list_tools()):
        if EXPECTED[tool.name] == "destructive":
            assert tool.description and tool.description.split()[0].startswith(
                ("DESTRUCTIVE", "SPENDS")
            ), tool.name


def test_read_tools_return_fortiflex_data(server):
    mcp, _ = server
    assert call(mcp, "fortiflex_list_programs") == [{"serialNumber": "P1", "accountId": 9}]
    assert call(mcp, "fortiflex_list_configs")[0]["name"] == "fgt-lab"
    assert call(mcp, "fortiflex_list_configs", {"program_serial": "P1"})[0]["id"] == 13
    assert call(mcp, "fortiflex_list_token_aliases") == {"fgt": 13}
    assert (
        call(mcp, "fortiflex_list_entitlements", {"config": "fgt-lab"})[0]["serialNumber"] == "SN1"
    )
    assert call(mcp, "fortiflex_list_entitlements", {"program_serial": "P1"})


def test_points_needs_the_program_account(server):
    mcp, flex = server
    flex.programs_ = [{"serialNumber": "NOACCT"}]
    with pytest.raises(ToolError, match="NOACCT has no accountId"):
        call(
            mcp,
            "fortiflex_points_usage",
            {
                "program_serial": "NOACCT",
                "start_date": "2026-12-01",
                "end_date": "2026-12-15",
            },
        )


def test_get_config_by_name_and_missing_id(server):
    mcp, _ = server
    assert call(mcp, "fortiflex_get_config", {"config": "FGT-LAB"})["id"] == 13
    assert call(mcp, "fortiflex_get_config", {"config": "99"}) is None


def test_list_entitlements_needs_a_config_or_program(server):
    mcp, _ = server
    with pytest.raises(ToolError, match="give config or program_serial"):
        call(mcp, "fortiflex_list_entitlements")


def test_describe_product_tool(server):
    mcp, _ = server
    assert call(mcp, "fortiflex_describe_product", {"product": "FSR"})["product_type_id"] == 10
    assert len(call(mcp, "fortiflex_describe_product")["products"]) == 6


def test_points_usage_passes_dates(server):
    mcp, flex = server
    original = flex.points
    seen: dict[str, Any] = {}

    seen_account: list[Any] = []

    def fake_points(program_serial, start, end, *, account_id=None):
        seen_account.append(account_id)
        seen.update(program_serial=program_serial, start=start, end=end)
        return [{"serialNumber": "SN1", "points": 0}]

    flex.points = fake_points  # type: ignore[method-assign]
    try:
        out = call(
            mcp,
            "fortiflex_points_usage",
            {
                "program_serial": "P1",
                "start_date": "2026-12-01",
                "end_date": "2026-12-15",
            },
        )
    finally:
        flex.points = original  # type: ignore[method-assign]
    assert out == [{"serialNumber": "SN1", "points": 0}]
    assert seen == {"program_serial": "P1", "start": "2026-12-01", "end": "2026-12-15"}
    assert seen_account == [9]


def test_create_config_tool_builds_from_friendly_names(server):
    mcp, flex = server
    cfg = call(
        mcp,
        "fortiflex_create_config",
        {
            "name": "soar-lab",
            "product": "FSR",
            "params": {"service_package": "FSRE", "users": 4},
        },
    )
    assert cfg["name"] == "soar-lab"
    body = flex.paths("configs/create")[0]
    assert body["productTypeId"] == 10
    assert body["parameters"] == [{"id": 69, "value": "FSRE"}, {"id": 70, "value": "4"}]


def test_create_config_tool_raw_parameters(server):
    mcp, flex = server
    call(
        mcp,
        "fortiflex_create_config",
        {
            "name": "x",
            "product": "FGT",
            "raw_parameters": [{"id": 43, "value": "FGTAVDB"}],
        },
    )
    assert flex.paths("configs/create")[0]["parameters"] == [{"id": 43, "value": "FGTAVDB"}]


def test_update_config_tool_merges(server):
    mcp, flex = server
    call(mcp, "fortiflex_update_config", {"config": "fgt-lab", "params": {"vdoms": 2}})
    assert flex.paths("configs/update")[0]["parameters"] == [{"id": 10, "value": "2"}]


def test_create_single_and_bulk_entitlements(server):
    mcp, flex = server
    single = call(mcp, "fortiflex_create_vm_entitlements", {"config": "fgt-lab", "count": 2})
    assert len(single) == 2 and single[0]["status"] == "PENDING"
    bulk = call(
        mcp,
        "fortiflex_bulk_create_vm_entitlements",
        {
            "specs": [
                {"alias": "fgt", "count": 1},
                {"config": "missing"},
            ]
        },
    )
    assert bulk["total"] == 2 and bulk["succeeded"] == 1 and bulk["failed"] == 1
    assert flex.paths("entitlements/vm/create")[0]["count"] == 2


def test_get_token_by_alias_and_tag(server):
    mcp, flex = server
    tok = call(mcp, "fortiflex_get_token", {"alias": "fgt", "tag": None})
    assert tok["created"] is True and tok["token"].startswith("NEW-")
    tagged = call(mcp, "fortiflex_get_token", {"alias": "fgt", "tag": "nothing-matches"})
    assert tagged["created"] is True
    assert flex.paths("entitlements/vm/create")


def test_get_token_unknown_alias_is_a_tool_error(server):
    mcp, _ = server
    with pytest.raises(ToolError, match="unknown FortiFlex token alias 'soar'"):
        call(mcp, "fortiflex_get_token", {"alias": "soar"})


def test_stop_reactivate_regenerate_report_per_serial(server):
    mcp, _ = server
    stopped = call(mcp, "fortiflex_stop_entitlements", {"serials": ["SN1", "GONE"]})
    assert stopped["succeeded"] == 1 and stopped["failed"] == 1
    reactivated = call(mcp, "fortiflex_reactivate_entitlements", {"serials": ["SN1"]})
    assert reactivated["results"][0]["value"][0]["status"] == "ACTIVE"
    regen = call(mcp, "fortiflex_regenerate_tokens", {"serials": ["SN1"]})
    assert regen["results"][0]["value"] == "TOK-SN1"


def test_client_is_built_once_and_lazily(flex_factory):
    built: list[int] = []

    def factory():
        built.append(1)
        return flex_factory(configs=[])

    mcp = build_server(factory)
    assert built == []  # no client until a tool runs
    call(mcp, "fortiflex_list_configs")
    call(mcp, "fortiflex_list_programs")
    assert built == [1]


def test_missing_credentials_surface_as_a_tool_error():
    def factory():
        raise FlexError("set FORTIFLEX_USER / FORTIFLEX_PASS")

    mcp = build_server(factory)
    with pytest.raises(ToolError, match="FORTIFLEX_USER"):
        call(mcp, "fortiflex_list_programs")


def test_main_serves_over_stdio(monkeypatch):
    from mcp.server.fastmcp import FastMCP

    from pyfortiflex import mcp_server

    served: list[str] = []
    monkeypatch.setattr(FastMCP, "run", lambda self, transport="stdio": served.append(transport))
    mcp_server.main()
    assert served == ["stdio"]
