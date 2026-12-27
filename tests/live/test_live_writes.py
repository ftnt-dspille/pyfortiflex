"""Live WRITE checks through the MCP layer. These SPEND FORTIFLEX POINTS.

Opt-in, and only on an account whose points you have agreed to spend:

    FORTIFLEX_LIVE=1 FORTIFLEX_LIVE_WRITES=1 FORTIFLEX_USER=... FORTIFLEX_PASS=... \\
        pytest tests/live/test_live_writes.py -v -s

What it does, on a throwaway config named ``mcp-live-test-<date>-<time>``:

  create config -> update config (multi-select FortiGuard) -> create 1 VM entitlement
  -> bulk create 2 (one by token alias) -> regenerate a token -> get_token by tag
  -> stop 3 -> reactivate 1 -> stop it again.

Every tool is called through ``build_server()``, the same path an agent takes, so the
tool's argument coercion and error text are exercised, not just the client methods.

The run always ends with every serial it created STOPPED (a ``finally`` stops any
that are still active). The config itself is left in place: FortiFlex has no tool
that deletes one, and an empty config costs nothing.

Set ``FORTIFLEX_LIVE_LOG=/path/to/file.json`` to keep a record of the run (serials,
points before and after, tool-call results). The file holds serials and must not be
committed; pass a path outside the repo.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from pyfortiflex import FlexError, FortiFlexClient, credentials_from_env
from pyfortiflex.mcp_server import build_server

pytestmark = pytest.mark.skipif(
    os.environ.get("FORTIFLEX_LIVE") != "1"
    or os.environ.get("FORTIFLEX_LIVE_WRITES") != "1"
    or credentials_from_env() is None,
    reason="live writes need FORTIFLEX_LIVE=1, FORTIFLEX_LIVE_WRITES=1 and FORTIFLEX_USER/PASS",
)

ALIAS = "mcp-live-test"


def _call(mcp: Any, name: str, args: dict[str, Any] | None = None) -> Any:
    """Run one tool through the MCP layer and return its structured result."""
    _, structured = asyncio.run(mcp.call_tool(name, args or {}))
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    return structured


@pytest.fixture(scope="module")
def run_log() -> Iterator[dict[str, Any]]:
    log: dict[str, Any] = {"steps": {}, "serials": {}, "points": {}}
    yield log
    path = os.environ.get("FORTIFLEX_LIVE_LOG")
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(log, fh, indent=2, default=str)


def _points_for(mcp: Any, program: str, serials: set[str], start: str, end: str) -> float:
    """Points the given serials used in the window, from the points-usage tool."""
    rows = _call(
        mcp,
        "fortiflex_points_usage",
        {"program_serial": program, "start_date": start, "end_date": end},
    )
    return round(
        sum(float(r.get("points") or 0) for r in rows if r.get("serialNumber") in serials), 2
    )


def test_every_write_tool_through_mcp(
    monkeypatch: pytest.MonkeyPatch, run_log: dict[str, Any]
) -> None:
    flex = FortiFlexClient.from_env()
    mcp = build_server(lambda: flex)
    program = str(flex.programs()[0]["serialNumber"])
    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    name = f"mcp-live-test-{stamp}"
    created: list[str] = []  # every serial this run created, stopped in finally
    stopped_now: set[str] = set()  # serials the test has confirmed STOPPED
    today = dt.date.today()
    window_start = (today - dt.timedelta(days=30)).isoformat()
    window_end = today.isoformat()
    try:
        # 1. create_config (no points)
        cfg = _call(
            mcp,
            "fortiflex_create_config",
            {"name": name, "product": "FGT", "params": {"cpu": 2, "service_package": "FC"}},
        )
        cid = int(cfg["id"])
        run_log["steps"]["create_config"] = {"id": cid, "parameters": cfg.get("parameters")}
        monkeypatch.setenv(f"FORTIFLEX_CONFIG_{ALIAS.upper().replace('-', '_')}", str(cid))

        # 2. update_config with a multi-select (FortiGuard, id 43 repeated per value)
        upd = _call(
            mcp,
            "fortiflex_update_config",
            {"config": str(cid), "params": {"fortiguard": ["FGTAVDB", "FGTDLDB"]}},
        )
        ids = [(p["id"], p["value"]) for p in upd.get("parameters") or []]
        multi = sorted(v for i, v in ids if i == 43)
        run_log["steps"]["update_config"] = {"parameters": ids}
        assert multi == ["FGTAVDB", "FGTDLDB"], ids
        assert any(i == 1 and v == "2" for i, v in ids), "update dropped the CPU parameter"

        # 3. create_vm_entitlements, one
        single = _call(
            mcp,
            "fortiflex_create_vm_entitlements",
            {"config": str(cid), "count": 1, "description": "mcp-live-test single"},
        )
        s1 = str(single[0]["serialNumber"])
        created.append(s1)
        run_log["serials"]["created"] = created
        run_log["steps"]["create_vm_entitlements"] = {"count": len(single)}

        # 4. bulk_create_vm_entitlements, two (one by alias, one by config id)
        bulk = _call(
            mcp,
            "fortiflex_bulk_create_vm_entitlements",
            {
                "specs": [
                    {"alias": ALIAS, "count": 1, "description": "mcp-live-test bulk alias"},
                    {"config": str(cid), "count": 1, "description": "mcp-live-test bulk id"},
                ]
            },
        )
        run_log["steps"]["bulk_create_vm_entitlements"] = {
            "total": bulk["total"],
            "succeeded": bulk["succeeded"],
            "failed": bulk["failed"],
        }
        assert bulk["failed"] == 0, bulk
        for item in bulk["results"]:
            for ent in item.get("value") or []:
                created.append(str(ent["serialNumber"]))
        run_log["serials"]["created"] = created
        assert len(created) == 3, created
        assert len(set(created)) == 3, created

        # 5. regenerate_tokens (invalidates the old token of s1; value is a secret)
        regen = _call(mcp, "fortiflex_regenerate_tokens", {"serials": [s1]})
        assert regen["failed"] == 0, "regenerate returned an error"
        run_log["steps"]["regenerate_tokens"] = {"succeeded": regen["succeeded"]}

        # 6. get_token by alias + tag: reuses the tagged entitlement, no new points
        tok = _call(
            mcp,
            "fortiflex_get_token",
            {"alias": ALIAS, "tag": "mcp-live-test single"},
        )
        run_log["steps"]["get_token"] = {
            "keys": sorted(tok),
            "reused_serial_is_s1": tok.get("serial_number") == s1,
            "created_new_points": tok.get("created"),
        }

        # 7. stop all three
        stopped = _call(mcp, "fortiflex_stop_entitlements", {"serials": created})
        run_log["steps"]["stop_entitlements"] = {"succeeded": stopped["succeeded"]}
        assert stopped["failed"] == 0, stopped

        # 8. reactivate one of them
        react = _call(mcp, "fortiflex_reactivate_entitlements", {"serials": [s1]})
        run_log["steps"]["reactivate_entitlements"] = {"succeeded": react["succeeded"]}
        assert react["failed"] == 0, react

        # 9. stop it again: leave everything STOPPED
        final = _call(mcp, "fortiflex_stop_entitlements", {"serials": [s1]})
        assert final["failed"] == 0, final
        stopped_now.update(created)
        ents = _call(mcp, "fortiflex_list_entitlements", {"config": str(cid)})
        statuses = {
            str(e["serialNumber"]): e.get("status") for e in ents if e["serialNumber"] in created
        }
        run_log["steps"]["final_status"] = {"all_stopped": set(statuses.values()) == {"STOPPED"}}
        assert set(statuses.values()) == {"STOPPED"}, statuses
        assert tok.get("created") is False, "get_token by tag must not buy a new entitlement"
    finally:
        for serial in created:
            if serial in stopped_now:
                continue
            try:
                _call(mcp, "fortiflex_stop_entitlements", {"serials": [serial]})
            except (FlexError, ToolError) as exc:  # cleanup must not hide the real failure
                run_log.setdefault("cleanup_errors", []).append(str(exc)[:200])
        if created:
            spent = _points_for(mcp, program, set(created), window_start, window_end)
            run_log["points"] = {
                "window": [window_start, window_end],
                "spent_by_test_serials": spent,
            }
