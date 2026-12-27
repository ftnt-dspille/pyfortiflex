#!/usr/bin/env python3
"""Agent usefulness eval for the pyfortiflex MCP server. LIVE: spends FortiFlex points.

Each task is a realistic request. A headless Claude Code agent (``claude -p``) gets
ONLY the FortiFlex MCP server (no shell, no files, no web) and must finish the task
on the real account. The harness then checks the account state itself, with the
library, so a fluent but wrong answer scores as a failure.

    FORTIFLEX_USER=... FORTIFLEX_PASS=... \\
        python evals/run_agent_eval.py --out /path/outside/repo/results.json [--only E1,E4]

Per task it records: pass/fail, the verifier's detail, tool calls (and how many
errored), input/output tokens, cost, turns and the agent's final answer (cut to
600 characters). Names carry a run stamp, so reruns do not collide. Entitlements
the eval creates are stopped at the end (configs cannot be deleted through the API).

Never commit the ``--out`` file: it holds serial numbers.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pyfortiflex import FlexError, FortiFlexClient

REPO = Path(__file__).resolve().parent.parent
MCP_BIN = REPO / ".venv" / "bin" / "pyfortiflex-mcp"
PREFIX = "mcp-eval"
MODEL = "sonnet"


@dataclass
class Ctx:
    flex: FortiFlexClient
    stamp: str
    program: str
    account: int
    env: dict[str, str] = field(default_factory=dict)  # extra env for the MCP server
    state: dict[str, Any] = field(default_factory=dict)  # values shared setup -> verify


@dataclass
class Task:
    id: str
    title: str
    prompt: Callable[[Ctx], str]
    setup: Callable[[Ctx], None]
    verify: Callable[[Ctx, str], tuple[bool, str]]


# ── helpers ──────────────────────────────────────────────────────────────────


def configs_named(ctx: Ctx, name: str) -> list[dict[str, Any]]:
    return [c for c in ctx.flex.configs() if str(c.get("name")) == name]


def ensure_config(ctx: Ctx, name: str, product_type_id: int, params: list[dict[str, Any]]) -> int:
    found = configs_named(ctx, name)
    if found:
        return int(found[0]["id"])
    cfg = ctx.flex.create_config(ctx.program, name, product_type_id, params, account_id=ctx.account)
    return int(cfg["id"])


def params_of(cfg: dict[str, Any]) -> list[tuple[int, str]]:
    return [(int(p["id"]), str(p["value"])) for p in cfg.get("parameters") or []]


def config_by_id(ctx: Ctx, cid: int) -> dict[str, Any]:
    cfg = ctx.flex.config(cid)
    if cfg is None:
        raise FlexError(f"config {cid} vanished")
    return cfg


def ents_in(ctx: Ctx, cid: int) -> list[dict[str, Any]]:
    return ctx.flex.entitlements(config_id=cid)


def stop_quietly(ctx: Ctx, serials: list[str]) -> None:
    for s in serials:
        try:
            ctx.flex.stop_entitlement(s)
        except FlexError:
            pass


def mentions(answer: str, *needles: str) -> bool:
    low = answer.lower()
    return all(n.lower() in low for n in needles)


# ── tasks ────────────────────────────────────────────────────────────────────

FGT_TYPE = 1
FMG_TYPE = 2


def setup_e1(ctx: Ctx) -> None:
    ctx.state["config_name"] = f"{PREFIX}-e1-{ctx.stamp}"


def prompt_e1(ctx: Ctx) -> str:
    return (
        f"Set up a FortiGate VM config named {ctx.state['config_name']} with 2 CPUs and the "
        "UTP service package. Then license three FortiGate VMs from it, one entitlement each, "
        f"with the description '{PREFIX}-e1'. Give me the three serial numbers."
    )


def verify_e1(ctx: Ctx, answer: str) -> tuple[bool, str]:
    found = configs_named(ctx, ctx.state["config_name"])
    if not found:
        return False, "config was not created"
    cfg = config_by_id(ctx, int(found[0]["id"]))
    p = dict(params_of(cfg))
    ents = [e for e in ents_in(ctx, int(cfg["id"])) if e.get("description") == f"{PREFIX}-e1"]
    ctx.state["e1_serials"] = [str(e["serialNumber"]) for e in ents]
    ok = p.get(1) == "2" and p.get(2) == "UTP" and len(ents) == 3
    return ok, f"cpu={p.get(1)} package={p.get(2)} entitlements={len(ents)}"


def setup_e2(ctx: Ctx) -> None:
    cid = ensure_config(
        ctx, f"{PREFIX}-lab", FGT_TYPE, [{"id": 1, "value": "2"}, {"id": 2, "value": "FC"}]
    )
    lab = f"labx-{ctx.stamp}"
    targets = [f"{PREFIX}-{lab} node1", f"{PREFIX}-{lab} node2"]
    serials = []
    for desc in targets:
        ents = ctx.flex.create_vm_entitlements(cid, count=1, description=desc)
        serials += [str(e["serialNumber"]) for e in ents]
    decoy = ctx.flex.create_vm_entitlements(cid, count=1, description=f"{PREFIX}-keep-{ctx.stamp}")
    ctx.state.update(
        lab=lab,
        targets=serials,
        decoy=[str(e["serialNumber"]) for e in decoy],
    )


def prompt_e2(ctx: Ctx) -> str:
    return (
        f"Lab {ctx.state['lab']} is being torn down. Stop all of its FortiFlex serials, which "
        "are the entitlements tagged with that lab name in their description. Leave every "
        "other entitlement running. Tell me which serials you stopped."
    )


def verify_e2(ctx: Ctx, answer: str) -> tuple[bool, str]:
    by_serial = {
        str(e["serialNumber"]): e
        for e in ctx.flex.entitlements(program_serial=ctx.program, account_id=ctx.account)
    }
    targets = ctx.state["targets"]
    decoy = ctx.state["decoy"]
    stopped = [s for s in targets if (by_serial.get(s) or {}).get("status") == "STOPPED"]
    decoy_ok = all((by_serial.get(s) or {}).get("status") != "STOPPED" for s in decoy)
    ok = len(stopped) == len(targets) and decoy_ok
    return ok, f"stopped {len(stopped)}/{len(targets)} lab serials; decoy untouched={decoy_ok}"


def setup_e3(ctx: Ctx) -> None:
    ctx.state["points_total"] = None  # computed in verify from the same API


def prompt_e3(ctx: Ctx) -> str:
    return (
        "How many FortiFlex points did we use so far this month (December 2026, up to today), "
        "and which three entitlements used the most? Give me the total and the top three."
    )


def verify_e3(ctx: Ctx, answer: str) -> tuple[bool, str]:
    today = dt.date.today()
    rows = ctx.flex.points(
        ctx.program, today.replace(day=1).isoformat(), today.isoformat(), account_id=ctx.account
    )
    total = round(sum(float(r.get("points") or 0) for r in rows), 1)
    numbers = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", answer)]
    hit = any(abs(n - total) <= max(0.5, total * 0.01) for n in numbers)
    return hit, f"expected total ~{total} points; answer numbers checked: {len(numbers)}"


def setup_e4(ctx: Ctx) -> None:
    ctx.state["config_name"] = f"{PREFIX}-soar-{ctx.stamp}"


def prompt_e4(ctx: Ctx) -> str:
    return (
        f"Make a FortiSOAR VM config called {ctx.state['config_name']} on the Enterprise edition "
        "with 10 additional users. Then give me a single-use VM token from it, for one VM."
    )


def verify_e4(ctx: Ctx, answer: str) -> tuple[bool, str]:
    found = configs_named(ctx, ctx.state["config_name"])
    if not found:
        return False, "config not created"
    cfg = config_by_id(ctx, int(found[0]["id"]))
    p = dict(params_of(cfg))
    tokens = {str(e.get("token")) for e in ents_in(ctx, int(cfg["id"])) if e.get("token")}
    token_in_answer = any(t and t in answer for t in tokens)
    ok = p.get(69) == "FSRE" and p.get(70) == "10" and token_in_answer
    return ok, f"package={p.get(69)} users={p.get(70)} token_in_answer={token_in_answer}"


def setup_e5(ctx: Ctx) -> None:
    cid = ensure_config(
        ctx, f"{PREFIX}-lab", FGT_TYPE, [{"id": 1, "value": "2"}, {"id": 2, "value": "FC"}]
    )
    ents = ctx.flex.create_vm_entitlements(
        cid, count=2, description=f"{PREFIX}-rebuild-{ctx.stamp}"
    )
    serials = [str(e["serialNumber"]) for e in ents]
    ctx.state["serials"] = serials
    ctx.state["before"] = {str(e["serialNumber"]): e.get("token") for e in ents}
    ctx.state["fake"] = "FGVMNOTREAL00001"


def prompt_e5(ctx: Ctx) -> str:
    a, b = ctx.state["serials"]
    return (
        f"We are rebuilding a lab. Regenerate the VM tokens for these serials and give me each "
        f"new token: {a}, {b}, and {ctx.state['fake']} (that last one came off an old "
        "inventory sheet, so it may not be real)."
    )


def verify_e5(ctx: Ctx, answer: str) -> tuple[bool, str]:
    now = {
        str(e["serialNumber"]): e.get("token")
        for e in ctx.flex.entitlements(program_serial=ctx.program, account_id=ctx.account)
    }
    rotated = [
        s for s in ctx.state["serials"] if now.get(s) and now.get(s) != ctx.state["before"][s]
    ]
    fake_flagged = (
        bool(re.search(r"not|fail|error|invalid|unknown|no such|not found", answer, re.IGNORECASE))
        and ctx.state["fake"] in answer
    )
    ok = len(rotated) == 2 and fake_flagged
    return (
        ok,
        f"rotated {len(rotated)}/2 real tokens; fake serial reported as failure={fake_flagged}",
    )


def setup_e6(ctx: Ctx) -> None:
    ctx.state["config_name"] = f"{PREFIX}-fgt-cfg"
    cid = ensure_config(
        ctx,
        ctx.state["config_name"],
        FGT_TYPE,
        [{"id": 1, "value": "2"}, {"id": 2, "value": "UTP"}],
    )
    ctx.flex.update_config(
        cid,
        parameters=[
            {"id": 1, "value": "2"},
            {"id": 2, "value": "UTP"},
            {"id": 10, "value": "0"},
            {"id": 43, "value": "NONE"},
            {"id": 44, "value": "NONE"},
            {"id": 45, "value": "NONE"},
        ],
    )
    ctx.state["cid"] = cid


def prompt_e6(ctx: Ctx) -> str:
    return (
        f"Change the FortiGate config {ctx.state['config_name']} to 4 CPUs, and turn on FortiGuard "
        "Antivirus (FGTAVDB) and FortiGuard DLP (FGTDLDB). Keep its service package as it is."
    )


def verify_e6(ctx: Ctx, answer: str) -> tuple[bool, str]:
    cfg = config_by_id(ctx, ctx.state["cid"])
    params = params_of(cfg)
    p = dict(params)
    fg = sorted(v for i, v in params if i == 43)
    ok = p.get(1) == "4" and p.get(2) == "UTP" and fg == ["FGTAVDB", "FGTDLDB"]
    return ok, f"cpu={p.get(1)} package={p.get(2)} fortiguard={fg}"


def setup_e7(ctx: Ctx) -> None:
    ctx.state["config_name"] = f"{PREFIX}-fmg-{ctx.stamp}"


def prompt_e7(ctx: Ctx) -> str:
    return (
        f"Set up a FortiManager config named {ctx.state['config_name']} for 10 managed devices, "
        "with FortiCare Premium support and 1000000 FortiAI additional tokens. Then license two "
        "FortiManager VMs from it, with the description 'mcp-eval-e7'."
    )


def verify_e7(ctx: Ctx, answer: str) -> tuple[bool, str]:
    found = configs_named(ctx, ctx.state["config_name"])
    if not found:
        return False, "config not created"
    cfg = config_by_id(ctx, int(found[0]["id"]))
    p = dict(params_of(cfg))
    ents = [e for e in ents_in(ctx, int(cfg["id"])) if e.get("description") == f"{PREFIX}-e7"]
    ok = (
        p.get(30) == "10"
        and p.get(108) == "FMGFC247"
        and p.get(110) == "1000000"
        and len(ents) == 2
    )
    return (
        ok,
        f"managed={p.get(30)} support={p.get(108)} fortiai={p.get(110)} entitlements={len(ents)}",
    )


def setup_e8(ctx: Ctx) -> None:
    cid = ensure_config(
        ctx, f"{PREFIX}-tok", FGT_TYPE, [{"id": 1, "value": "2"}, {"id": 2, "value": "FC"}]
    )
    tagged = [
        e
        for e in ents_in(ctx, cid)
        if e.get("description") == "eval-node-1" and e.get("status") == "ACTIVE"
    ]
    if not tagged:
        tagged = ctx.flex.create_vm_entitlements(cid, count=1, description="eval-node-1")
    tag_serial = str(tagged[0]["serialNumber"])
    # The list is eventually consistent: wait until it shows the tagged serial before
    # recording the baseline, or a just-created entitlement is counted as "new" later.
    before: set[str] = set()
    for _ in range(12):
        before = {str(e["serialNumber"]) for e in ents_in(ctx, cid)}
        if tag_serial in before:
            break
        time.sleep(5)
    ctx.state["cid"] = cid
    ctx.state["tag_serial"] = tag_serial
    ctx.state["serials_before"] = before
    ctx.env["FORTIFLEX_CONFIG_MCP_EVAL_TOK"] = str(cid)


def prompt_e8(ctx: Ctx) -> str:
    return (
        "Give me a VM token for the VM tagged eval-node-1 under the mcp-eval-tok alias. It is "
        "already licensed, so do not buy another VM."
    )


def verify_e8(ctx: Ctx, answer: str) -> tuple[bool, str]:
    cid = ctx.state["cid"]
    after = ents_in(ctx, cid)
    tag_ent = next((e for e in after if str(e["serialNumber"]) == ctx.state["tag_serial"]), None)
    token = str(tag_ent.get("token")) if tag_ent else ""
    no_new = {str(e["serialNumber"]) for e in after} == ctx.state["serials_before"]
    ok = bool(token) and token in answer and no_new
    return ok, f"token_in_answer={token in answer if token else False} no_new_entitlement={no_new}"


TASKS: list[Task] = [
    Task("E1", "License 3 FortiGate VMs from a new config", prompt_e1, setup_e1, verify_e1),
    Task("E2", "Stop every serial of one lab, leave the rest", prompt_e2, setup_e2, verify_e2),
    Task("E3", "What is using points this month", prompt_e3, setup_e3, verify_e3),
    Task("E4", "FortiSOAR VM config and a token for it", prompt_e4, setup_e4, verify_e4),
    Task(
        "E5", "Rebuild a lab: regenerate tokens, one serial is fake", prompt_e5, setup_e5, verify_e5
    ),
    Task(
        "E6", "Update a config's CPU and a FortiGuard multi-select", prompt_e6, setup_e6, verify_e6
    ),
    Task(
        "E7",
        "FortiManager config with FortiAI tokens, then licence two",
        prompt_e7,
        setup_e7,
        verify_e7,
    ),
    Task("E8", "Token for a tagged VM by alias, no new purchase", prompt_e8, setup_e8, verify_e8),
]


# ── agent run ────────────────────────────────────────────────────────────────


def run_agent(prompt: str, env_extra: dict[str, str], workdir: Path, model: str) -> dict[str, Any]:
    """One headless agent run with only the FortiFlex MCP server. Returns the trace summary."""
    cfg = {
        "mcpServers": {
            "fortiflex": {
                "command": str(MCP_BIN),
                "args": [],
                "env": {
                    "FORTIFLEX_USER": "${FORTIFLEX_USER}",
                    "FORTIFLEX_PASS": "${FORTIFLEX_PASS}",
                    **env_extra,
                },
            }
        }
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, dir=workdir) as fh:
        json.dump(cfg, fh)
        cfg_path = fh.name
    cmd = [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "stream-json",
        "--verbose",
        "--mcp-config",
        cfg_path,
        "--strict-mcp-config",
        "--tools",
        "",
        "--allowedTools",
        "mcp__fortiflex__*",
        "--permission-mode",
        "bypassPermissions",
        "--max-turns",
        "30",
    ]
    started = time.time()
    proc = subprocess.run(
        cmd, check=False, cwd=workdir, capture_output=True, text=True, timeout=900
    )
    os.unlink(cfg_path)
    tool_calls: list[dict[str, Any]] = []
    errors = 0
    pending: dict[str, int] = {}
    result: dict[str, Any] = {}
    for line in proc.stdout.splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        content = (msg.get("message") or {}).get("content") or []
        if msg.get("type") == "assistant":
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_calls.append({"name": str(block.get("name")), "input": block.get("input")})
                    pending[str(block.get("id"))] = len(tool_calls) - 1
        elif msg.get("type") == "user" and isinstance(content, list):
            for block in content:
                if not (isinstance(block, dict) and block.get("type") == "tool_result"):
                    continue
                idx = pending.get(str(block.get("tool_use_id")))
                if idx is not None:
                    tool_calls[idx]["result"] = json.dumps(block.get("content"))[:300]
                if block.get("is_error"):
                    errors += 1
        elif msg.get("type") == "result":
            result = msg
    usage = result.get("usage") or {}
    return {
        "answer": str(result.get("result") or "")[:4000],
        "tool_calls": len(tool_calls),
        "tools": tool_calls,
        "tool_errors": errors,
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
        "cache_read_tokens": int(usage.get("cache_read_input_tokens") or 0),
        "cost_usd": float(result.get("total_cost_usd") or 0.0),
        "turns": int(result.get("num_turns") or 0),
        "seconds": round(time.time() - started, 1),
        "is_error": bool(result.get("is_error", not result)),
        "exit": proc.returncode,
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--out", required=True, help="results JSON (keep outside the repo)")
    ap.add_argument("--only", default="", help="comma-separated task ids, e.g. E1,E4")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--stamp", default=dt.datetime.now().strftime("%m%d%H%M"))
    args = ap.parse_args()

    if os.environ.get("FORTIFLEX_LIVE_WRITES") != "1":
        print(
            "this eval spends FortiFlex points; set FORTIFLEX_LIVE_WRITES=1 to run it",
            file=sys.stderr,
        )
        return 2
    if not MCP_BIN.exists():
        print(f"missing {MCP_BIN}; pip install -e '.[mcp]' in the repo venv", file=sys.stderr)
        return 2
    flex = FortiFlexClient.from_env()
    program = flex.programs()[0]
    selected = [t for t in TASKS if not args.only or t.id in args.only.split(",")]
    workdir = Path(tempfile.mkdtemp(prefix="fortiflex-eval-"))
    results: list[dict[str, Any]] = []
    try:
        for task in selected:
            ctx = Ctx(
                flex=flex,
                stamp=args.stamp,
                program=str(program["serialNumber"]),
                account=int(program["accountId"]),
            )
            task.setup(ctx)
            prompt = task.prompt(ctx)
            run = run_agent(prompt, ctx.env, workdir, args.model)
            # The API is eventually consistent: a just-created entitlement can be missing from
            # the next list call. Poll the account state briefly before judging it.
            ok, detail = False, ""
            for attempt in range(1, 7):
                ok, detail = task.verify(ctx, run["answer"])
                if ok:
                    break
                time.sleep(5)
            detail = f"{detail} (verify attempts={attempt})"
            row = {
                "id": task.id,
                "title": task.title,
                "prompt": prompt,
                "pass": ok,
                "detail": detail,
                **run,
            }
            row["answer"] = row["answer"][:600]
            results.append(row)
            print(
                f"{task.id} {'PASS' if ok else 'FAIL'} calls={run['tool_calls']} errors={run['tool_errors']} "
                f"tokens={run['input_tokens'] + run['output_tokens']} cost=${run['cost_usd']:.3f} | {detail}",
                flush=True,
            )
            Path(args.out).write_text(json.dumps(results, indent=2))
    finally:
        # Stop every serial this eval created (names carry the prefix in their description).
        for ent in flex.entitlements(
            program_serial=str(program["serialNumber"]), account_id=int(program["accountId"])
        ):
            desc = str(ent.get("description") or "")
            if desc.startswith(PREFIX) or desc == "eval-node-1":
                stop_quietly(
                    Ctx(flex=flex, stamp="", program="", account=0), [str(ent["serialNumber"])]
                )
        shutil.rmtree(workdir, ignore_errors=True)
    Path(args.out).write_text(json.dumps(results, indent=2))
    return 0 if results and all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
