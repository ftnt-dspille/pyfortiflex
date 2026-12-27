"""MCP server (stdio) for FortiFlex: ``pyfortiflex-mcp``.

Credentials and config aliases come from the environment of the server process:
``FORTIFLEX_USER`` / ``FORTIFLEX_PASS`` (or ``FORTIFLEX_API_ID`` /
``FORTIFLEX_PASSWORD``), and ``FORTIFLEX_CONFIG_<ALIAS>=<configId>`` for token
aliases. The client is created on the first tool call, so the server starts even
when the credentials are missing and the first tool then reports the error.

Every tool returns data or raises. A bulk tool returns a per-item report instead
of raising, so one bad serial does not hide the others.

Tool annotations follow the MCP hints: ``readOnlyHint`` for reads;
``destructiveHint`` for anything that stops a licence, regenerates a token or
spends points. Those tools say so in their descriptions. There is no confirm
parameter: the agent's tool-call approval is the gate.

Install with ``pip install "pyfortiflex[mcp]"`` and register with Claude Code:

    claude mcp add fortiflex -e FORTIFLEX_USER=... -e FORTIFLEX_PASS=... -- pyfortiflex-mcp
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .bulk import (
    create_vm_entitlements_bulk,
    reactivate_entitlements_bulk,
    regenerate_tokens_bulk,
    stop_entitlements_bulk,
)
from .catalog import create_config_for_product, describe_product, update_config_values
from .client import FlexError, FortiFlexClient
from .tokens import config_aliases, token_for_alias

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)

INSTRUCTIONS = (
    "FortiFlex (FortiCloud licensing) for FortiGate, FortiManager, FortiAnalyzer and "
    "FortiSOAR VMs. Start with fortiflex_list_programs and fortiflex_list_configs. "
    "Build configs from fortiflex_describe_product keys, not raw ids. Tools marked "
    "SPENDS POINTS buy entitlements; tools marked DESTRUCTIVE stop licences or "
    "invalidate tokens."
)


def _account_of(c: FortiFlexClient, program_serial: str) -> int:
    account = c.program_account_id(program_serial)
    if account is None:
        raise FlexError(f"program {program_serial} has no accountId in FortiFlex")
    return account


def build_server(client_factory: Callable[[], FortiFlexClient] | None = None) -> FastMCP:
    """The FortiFlex MCP server. ``client_factory`` defaults to ``FortiFlexClient.from_env``."""
    factory = client_factory or FortiFlexClient.from_env
    cache: dict[str, FortiFlexClient] = {}

    def client() -> FortiFlexClient:
        if "c" not in cache:
            cache["c"] = factory()
        return cache["c"]

    mcp = FastMCP("pyfortiflex", instructions=INSTRUCTIONS)

    # ── read-only ─────────────────────────────────────────────────────────
    @mcp.tool(annotations=READ)
    def fortiflex_list_programs() -> list[dict[str, Any]]:
        """READ-ONLY. List the FortiFlex programs (serialNumber, accountId, dates) this
        IAM user can see. Their serial numbers are needed for configs and points."""
        return [dict(p) for p in client().programs()]

    @mcp.tool(annotations=READ)
    def fortiflex_list_configs(program_serial: str | None = None) -> list[dict[str, Any]]:
        """READ-ONLY. List configs (id, name, status, productType, parameters) across all
        programs, or only the program given by program_serial."""
        return [dict(c) for c in client().configs(program_serial)]

    @mcp.tool(annotations=READ)
    def fortiflex_get_config(config: str) -> dict[str, Any] | None:
        """READ-ONLY. One config by numeric id or exact name, with its parameters.
        Returns null when no config has that id."""
        c = client()
        found = c.config(c.resolve_config_id(config))
        return dict(found) if found is not None else None

    @mcp.tool(annotations=READ)
    def fortiflex_describe_product(product: str | None = None) -> dict[str, Any]:
        """READ-ONLY. With no product: the product codes (FGT, FGT-ALC, FMG, FAZ, FSR).
        With a code or productTypeId: its parameters by friendly key (cpu,
        service_package, vdoms, users, ...) with FortiFlex ids and allowed values.
        Use these keys in the params of fortiflex_create_config and fortiflex_update_config."""
        return describe_product(product)

    @mcp.tool(annotations=READ)
    def fortiflex_list_token_aliases() -> dict[str, int]:
        """READ-ONLY. Token aliases (e.g. soar-ent, fgt) and the config id each maps to,
        read from FORTIFLEX_CONFIG_<ALIAS> environment variables. Makes no API call."""
        return config_aliases()

    @mcp.tool(annotations=READ)
    def fortiflex_list_entitlements(
        config: str | None = None, program_serial: str | None = None
    ) -> list[dict[str, Any]]:
        """READ-ONLY. Entitlements (serialNumber, status, tokenStatus, description) of one
        config (numeric id or exact name) or of one program. Give one of the two."""
        c = client()
        if config:
            return [dict(e) for e in c.entitlements(config_id=c.resolve_config_id(config))]
        if program_serial:
            account = _account_of(c, program_serial)
            return [
                dict(e) for e in c.entitlements(program_serial=program_serial, account_id=account)
            ]
        raise FlexError("give config or program_serial")

    @mcp.tool(annotations=READ)
    def fortiflex_points_usage(
        program_serial: str, start_date: str, end_date: str
    ) -> list[dict[str, Any]]:
        """READ-ONLY. Point usage per entitlement between two dates (YYYY-MM-DD). This is
        usage, not the account's remaining balance: no balance endpoint is exposed."""
        c = client()
        rows = c.points(
            program_serial,
            start_date,
            end_date,
            account_id=_account_of(c, program_serial),
        )
        return [dict(p) for p in rows]

    # ── configs ───────────────────────────────────────────────────────────
    @mcp.tool(annotations=WRITE)
    def fortiflex_create_config(
        name: str,
        product: str,
        params: dict[str, Any] | None = None,
        raw_parameters: list[dict[str, Any]] | None = None,
        program_serial: str | None = None,
        account_id: int | None = None,
    ) -> dict[str, Any]:
        """WRITE. Create a FortiFlex config for a product code (FGT, FMG, FAZ, FSR) from
        params, a dict of friendly key -> value (see fortiflex_describe_product). For a
        parameter the catalog does not know, or a multi-select, use raw_parameters:
        [{"id": 1, "value": "2"}]. Creates no entitlements and spends no points; the
        entitlements you later create from it do. program_serial is needed only when
        the account has several programs."""
        cfg = create_config_for_product(
            client(),
            name,
            product,
            params,
            raw_parameters,
            program_serial=program_serial,
            account_id=account_id,
        )
        return dict(cfg)

    @mcp.tool(annotations=WRITE)
    def fortiflex_update_config(
        config: str,
        name: str | None = None,
        params: dict[str, Any] | None = None,
        raw_parameters: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """WRITE. Rename a config (numeric id or exact name) and/or change parameters.
        params and raw_parameters are merged onto the config's existing parameters, so
        parameters you do not name keep their value. Changes what entitlements created
        from the config get. Spends no points."""
        return dict(
            update_config_values(client(), config, name=name, values=params, raw=raw_parameters)
        )

    # ── entitlements ──────────────────────────────────────────────────────
    @mcp.tool(annotations=DESTRUCTIVE)
    def fortiflex_create_vm_entitlements(
        config: str, count: int = 1, description: str = "", end_date: str | None = None
    ) -> list[dict[str, Any]]:
        """SPENDS POINTS. Create `count` VM entitlements on one config (numeric id or exact
        name). Each one is paid for from the account's points. Returns the new entitlements
        (serialNumber, status, description); new ones may be PENDING for a while."""
        c = client()
        ents = c.create_vm_entitlements(
            c.resolve_config_id(config),
            count=count,
            description=description,
            end_date=end_date,
        )
        return [dict(e) for e in ents]

    @mcp.tool(annotations=DESTRUCTIVE)
    def fortiflex_bulk_create_vm_entitlements(specs: list[dict[str, Any]]) -> dict[str, Any]:
        """SPENDS POINTS. Create VM entitlements for many configs in one call. Each spec is
        {"alias": "soar-ent" | "config": "<id or name>", "count": 1, "description": "...",
        "end_date": "YYYY-MM-DD", "folder_path": "My Assets"}; only alias or config is
        required. Each spec is its own item: the report lists the entitlements created
        for each, or the error, and a failed spec does not stop the others."""
        return create_vm_entitlements_bulk(client(), specs).as_dict()

    @mcp.tool(annotations=DESTRUCTIVE)
    def fortiflex_get_token(alias: str, tag: str | None = None) -> dict[str, Any]:
        """DESTRUCTIVE + may SPEND POINTS. Return a single-use VM token for the config
        behind a token alias (see fortiflex_list_token_aliases). With tag, reuse the
        entitlement whose description is exactly the tag (or starts "tag (") and regenerate
        its token, which invalidates that serial's previous token. With no matching tag,
        create a new VM entitlement (spends points) and return its token. The result
        includes the token: a secret, so do not paste it into logs."""
        return token_for_alias(client(), alias, tag=tag).as_dict()

    @mcp.tool(annotations=DESTRUCTIVE)
    def fortiflex_stop_entitlements(serials: list[str]) -> dict[str, Any]:
        """DESTRUCTIVE. Stop entitlements by serial number. A VM still licensed with a
        stopped serial loses its license. Returns a per-serial report."""
        return stop_entitlements_bulk(client(), serials).as_dict()

    @mcp.tool(annotations=WRITE)
    def fortiflex_reactivate_entitlements(serials: list[str]) -> dict[str, Any]:
        """WRITE. Reactivate STOPPED entitlements by serial number. Returns a per-serial
        report."""
        return reactivate_entitlements_bulk(client(), serials).as_dict()

    @mcp.tool(annotations=DESTRUCTIVE)
    def fortiflex_regenerate_tokens(serials: list[str]) -> dict[str, Any]:
        """DESTRUCTIVE. A fresh single-use token for each serial. Each call invalidates that
        serial's previous token, so use it right before a VM redeems. Returns a per-serial
        report whose value is the new token (a secret)."""
        return regenerate_tokens_bulk(client(), serials).as_dict()

    return mcp


def main() -> None:
    """Entry point for ``pyfortiflex-mcp``: serve over stdio."""
    build_server().run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
