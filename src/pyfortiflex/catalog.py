"""Product and parameter catalog: build a FortiFlex config from friendly names.

FortiFlex configs are addressed by ``productTypeId`` and numeric parameter ids
(``{"id": 1, "value": "2"}``). Agents should not need those numbers. This module
maps a product code (``FGT``, ``FSR``...) and friendly keys (``cpu``,
``service_package``, ``users``...) onto them, and checks values against the
allowed codes. A value may be the code (``ENT``) or its description
(``Enterprise``), case-insensitively.

The ids and labels were read back from live FortiFlex configs (and match the
legacy ``param_catalog`` helper). A parameter not listed here is still reachable
through the ``raw`` list that every helper accepts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .client import FlexError, FortiFlexClient
from .types import Config


@dataclass(frozen=True)
class ParamSpec:
    key: str  # friendly name, e.g. "cpu"
    id: int  # FortiFlex parameter id
    label: str
    values: Mapping[str, str] | None = None  # code -> description; None = free value
    required: bool = False  # FortiFlex refuses a config create without it

    def resolve(self, value: object) -> str:
        """The wire value for ``value``: a code, or a description matched to its code."""
        text = str(value).strip()
        if not self.values:
            return text
        for code, label in self.values.items():
            if text.upper() == code.upper() or text.lower() == label.lower():
                return code
        allowed = ", ".join(f"{c} ({label})" for c, label in self.values.items())
        raise FlexError(f"{self.key}: {text!r} is not one of: {allowed}")


@dataclass(frozen=True)
class ProductSpec:
    product_type_id: int
    name: str
    params: tuple[ParamSpec, ...]

    def param(self, key: str) -> ParamSpec | None:
        wanted = _key(key)
        return next((p for p in self.params if p.key == wanted), None)


# Product code -> productTypeId. A code names one product type; the same family
# can have several (FortiGate Service Bundle vs A La Carte), so codes pick the
# default and a numeric productTypeId picks any.
PRODUCT_CODES: dict[str, int] = {
    "FGT": 1,
    "FGT-ALC": 4,
    "FMG": 2,
    "FAZ": 7,
    "FSR": 10,
    "SOAR": 10,
}

_PRODUCTS: dict[int, ProductSpec] = {
    1: ProductSpec(
        1,
        "FortiGate VM Service Bundle",
        (
            ParamSpec("cpu", 1, "CPU Size"),
            ParamSpec(
                "service_package",
                2,
                "Service Package",
                {
                    "FC": "FortiCare",
                    "UTP": "UTP",
                    "ENT": "Enterprise",
                    "ATP": "ATP",
                    "UTM": "UTM (no longer available)",
                },
            ),
            ParamSpec("vdoms", 10, "VDOMs"),
            ParamSpec(
                "fortiguard",
                43,
                "FortiGuard Services",
                {
                    "FGTAVDB": "Advanced Malware Protection",
                    "FGTFAIS": "AI-Based In-line Sandbox",
                    "FGTISSS": "FortiGuard OT Security Service",
                    "FGTDLDB": "FortiGuard DLP",
                    "FGTFGSA": "FortiGuard Attack Surface Security Service",
                },
            ),
            ParamSpec(
                "cloud_services",
                44,
                "Cloud Services",
                {
                    "FGTFAMS": "FortiGate Cloud Management",
                    "FGTSWNM": "SD-WAN Underlay",
                    "FGTSOCA": "SOCaaS",
                    "FGTFAZC": "FortiAnalyzer Cloud",
                    "FGTSWOS": "Cloud-based Overlay-as-a-Service",
                    "FGTFSPA": "SD-WAN Connector for FortiSASE",
                },
            ),
            ParamSpec("support_services", 45, "Support Services", {"FGTFCELU": "FC Elite Upgrade"}),
        ),
    ),
    2: ProductSpec(
        2,
        "FortiManager VM",
        (
            ParamSpec("managed_devices", 30, "Managed Devices"),
            # Required: FortiFlex refuses a create without it (observed 400 "Please provide value for mandatory...").
            ParamSpec("adoms", 9, "ADOMs", required=True),
            # 108-110 were read back from live FortiManager configs. Observed values only
            # (FMGFC247, FMGFCEL; NONE, FMGAISN; a token count), so none is restricted:
            # an unseen code passes through and FortiFlex decides whether it is valid.
            ParamSpec("service_package", 108, "Service Package"),
            ParamSpec("addons", 109, "Addons"),
            ParamSpec("fortiai_tokens", 110, "FortiAI Additional Tokens"),
        ),
    ),
    4: ProductSpec(
        4,
        "FortiGate VM A La Carte",
        (
            ParamSpec("cpu", 6, "CPU Size"),
            ParamSpec(
                "fortiguard",
                7,
                "FortiGuard Services",
                {
                    "IPS": "Intrusion Prevention",
                    "AVDB": "Advanced Malware Protection",
                    "FURLDNS": "Web, DNS & Video Filtering",
                    "FGSA": "Attack Surface Security Service",
                    "ISSS": "OT Security Service",
                    "DLDB": "DLP",
                    "FAIS": "AI-Based InLine Sandbox",
                    "FURL": "Web & Video Filtering (no longer available)",
                    "IOTH": "IOT Detection (no longer available)",
                },
            ),
            ParamSpec(
                "support_services",
                8,
                "Support Services",
                {"FC247": "FortiCare Premium", "ASET": "FortiCare Elite"},
            ),
            ParamSpec("vdoms", 11, "VDOMs"),
            ParamSpec(
                "cloud_services",
                12,
                "Cloud Services",
                {
                    "FAMS": "FortiGate Cloud",
                    "SWNM": "SD-WAN Underlay",
                    "AFAC": "FortiAnalyzer Cloud with SOCaaS",
                    "FAZC": "FortiAnalyzer Cloud",
                    "FSPA": "SD-WAN Connector for FortiSASE SPA",
                    "SWOS": "Cloud-based Overlay-as-a-Service",
                    "FMGC": "FortiManager Cloud (no longer available)",
                },
            ),
        ),
    ),
    7: ProductSpec(
        7,
        "FortiAnalyzer VM",
        (
            ParamSpec("daily_storage_gb", 21, "Daily Storage (GB)"),
            ParamSpec("adoms", 22, "ADOMs"),
            ParamSpec(
                "support_services", 23, "Support Services", {"FAZFC247": "FortiCare Premium"}
            ),
            ParamSpec(
                "addons",
                58,
                "Addons",
                {
                    "FAZISSS": "OT Security Service",
                    "FAZFGSA": "Attack Surface Security Service",
                    "FAZAISN": "FortiAI Service",
                },
            ),
        ),
    ),
    10: ProductSpec(
        10,
        "FortiSOAR VM",
        (
            ParamSpec(
                "service_package",
                69,
                "Service Package",
                {
                    "FSRE": "Enterprise Edition",
                    "FSRM": "Multi Tenant Edition - Manager",
                    "FSRD": "Multi Tenant Edition - Tenant Node - Single User",
                    "FSRR": "Multi Tenant Edition - Tenant Node - Multi User",
                },
            ),
            ParamSpec("users", 70, "Additional Users License"),
            ParamSpec("addons", 71, "Addons", {"FSRTIMS": "Threat Intelligence Management"}),
        ),
    ),
}


def _key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def product_type_for(product: str | int) -> int:
    """A productTypeId from a product code (``FSR``) or a numeric id (``10``)."""
    if isinstance(product, int):
        return product
    s = str(product).strip()
    if s.isdigit():
        return int(s)
    code = PRODUCT_CODES.get(s.upper())
    if code is None:
        raise FlexError(
            f"unknown FortiFlex product {s!r}; use one of {', '.join(PRODUCT_CODES)} "
            "or a productTypeId"
        )
    return code


def product_spec(product: str | int) -> ProductSpec:
    ptid = product_type_for(product)
    spec = _PRODUCTS.get(ptid)
    if spec is None:
        raise FlexError(
            f"no parameter catalog for productTypeId {ptid}; pass raw parameters instead"
        )
    return spec


def describe_product(product: str | int | None = None) -> dict[str, Any]:
    """Without ``product``: the product codes. With one: its friendly parameter keys,
    FortiFlex ids and allowed values (a dict of code -> description, or None when
    the value is free)."""
    if product is None:
        return {
            "products": [
                {"code": code, "product_type_id": ptid, "name": _PRODUCTS[ptid].name}
                for code, ptid in PRODUCT_CODES.items()
            ]
        }
    spec = product_spec(product)
    return {
        "product_type_id": spec.product_type_id,
        "name": spec.name,
        "parameters": [
            {
                "key": p.key,
                "id": p.id,
                "label": p.label,
                "required": p.required,
                "values": dict(p.values) if p.values else None,
            }
            for p in spec.params
        ],
    }


def build_parameters(
    product: str | int,
    values: Mapping[str, Any] | None = None,
    raw: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The FortiFlex ``parameters`` list for ``values`` (friendly key -> value), plus
    ``raw`` entries (``{"id": n, "value": "..."}``) for anything not in the catalog.

    A multi-select parameter takes a list of values: each becomes one entry with the
    same id. That is the shape FortiFlex returns for a multi-select (a FortiGate A La
    Carte's FortiGuard services read back as several entries with id 7). ``raw`` entries
    (``{"id": n, "value": "..."}``) cover anything not in the catalog. Raises
    :class:`FlexError` on an unknown key, a bad value or a malformed raw entry."""
    spec = product_spec(product)
    out: list[dict[str, Any]] = []
    for key, value in (values or {}).items():
        if value is None:
            continue
        param = spec.param(key)
        if param is None:
            known = ", ".join(p.key for p in spec.params)
            raise FlexError(f"{spec.name} has no parameter {key!r}; known keys: {known}")
        if isinstance(value, dict):
            raise FlexError(f"{param.key}: give a value or a list of values, not a mapping")
        items = list(value) if isinstance(value, (list, tuple, set)) else [value]
        if not items:
            raise FlexError(f"{param.key}: an empty list sets nothing; leave the key out")
        out.extend({"id": param.id, "value": param.resolve(item)} for item in items)
    for entry in raw or []:
        try:
            out.append({"id": int(entry["id"]), "value": str(entry["value"])})
        except (KeyError, TypeError, ValueError) as e:
            raise FlexError(f"raw parameter needs integer id and value, got {entry!r}") from e
    return out


def _only_program(client: FortiFlexClient) -> str:
    serials = [str(p["serialNumber"]) for p in client.programs() if p.get("serialNumber")]
    if len(serials) == 1:
        return serials[0]
    if not serials:
        raise FlexError("this FortiFlex account lists no program")
    raise FlexError(f"several programs; pass program_serial one of: {', '.join(serials)}")


def create_config_for_product(
    client: FortiFlexClient,
    name: str,
    product: str | int,
    values: Mapping[str, Any] | None = None,
    raw: Sequence[Mapping[str, Any]] | None = None,
    *,
    program_serial: str | None = None,
    account_id: int | None = None,
) -> Config:
    """Create a config for ``product`` from friendly values. Creates no entitlements."""
    params = build_parameters(product, values, raw)
    return client.create_config(
        program_serial or _only_program(client),
        name,
        product_type_for(product),
        params,
        account_id=account_id,
    )


def update_config_values(
    client: FortiFlexClient,
    config: int | str,
    *,
    name: str | None = None,
    values: Mapping[str, Any] | None = None,
    raw: Sequence[Mapping[str, Any]] | None = None,
) -> Config:
    """Rename a config and/or set parameters. Every parameter id you set replaces all
    of that id's current entries (so a multi-select is set whole); ids you do not set
    keep their entries. The full resulting list is sent, so this holds whether FortiFlex
    replaces or merges the list server-side."""
    cid = client.resolve_config_id(config)
    cfg = client.config(cid)
    if cfg is None:
        raise FlexError(f"FortiFlex config {cid} not found")
    params: list[dict[str, Any]] | None = None
    if values or raw:
        ptid = (cfg.get("productType") or {}).get("id")
        if ptid is None:
            raise FlexError(f"config {cid} has no productType id; cannot map parameters")
        new = build_parameters(int(ptid), values, raw)
        touched = {int(p["id"]) for p in new}
        kept = [
            {"id": int(p["id"]), "value": str(p["value"])}
            for p in cfg.get("parameters") or []
            if p.get("id") is not None
            and p.get("value") is not None
            and int(p["id"]) not in touched
        ]
        params = kept + new
    return client.update_config(cid, name=name, parameters=params)


__all__ = [
    "PRODUCT_CODES",
    "ParamSpec",
    "ProductSpec",
    "build_parameters",
    "create_config_for_product",
    "describe_product",
    "product_spec",
    "product_type_for",
    "update_config_values",
]
