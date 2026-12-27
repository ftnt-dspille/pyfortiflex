"""Bulk operations with per-item results.

Each batch runs every item even when some fail. A failed item is recorded with its
error and the batch returns normally, so a 20-serial stop where serial 7 is unknown
reports 19 successes and 1 error instead of raising halfway through.

Items are independent FortiFlex calls, not one transaction: a success is final
even if a later item fails.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .client import FlexError, FortiFlexClient, match_config
from .tokens import alias_config_id
from .types import Config


@dataclass
class ItemResult:
    item: str  # what the input named: a serial, or a spec's alias/config
    ok: bool
    value: Any = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"item": self.item, "ok": self.ok}
        if self.ok:
            out["value"] = self.value
        else:
            out["error"] = self.error
        return out


@dataclass
class BulkReport:
    results: list[ItemResult] = field(default_factory=list)

    @property
    def succeeded(self) -> int:
        return sum(1 for r in self.results if r.ok)

    @property
    def failed(self) -> int:
        return len(self.results) - self.succeeded

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": len(self.results),
            "succeeded": self.succeeded,
            "failed": self.failed,
            "results": [r.as_dict() for r in self.results],
        }


def run_batch(items: Iterable[tuple[str, Callable[[], Any]]]) -> BulkReport:
    """Run each ``(label, action)``; record its value, or its error and move on."""
    report = BulkReport()
    for label, action in items:
        try:
            report.results.append(ItemResult(label, True, value=action()))
        except Exception as e:  # noqa: BLE001 -- one item failure must not stop the batch
            report.results.append(ItemResult(label, False, error=str(e) or type(e).__name__))
    return report


class _ConfigIndex:
    """Resolves config names with one ``configs/list`` sweep per batch, not per item."""

    def __init__(self, client: FortiFlexClient) -> None:
        self._client = client
        self._configs: list[Config] | None = None

    def resolve(self, ref: int | str) -> int:
        if isinstance(ref, int) or str(ref).strip().isdigit():
            return int(ref)
        if self._configs is None:
            self._configs = self._client.configs()
        return match_config(self._configs, str(ref))


def _unique(serials: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for s in (str(x).strip() for x in serials):
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _require_serial(serial: str) -> str:
    if not serial:
        raise FlexError("empty serial number")
    return serial


def create_vm_entitlements_bulk(
    client: FortiFlexClient,
    specs: Sequence[Mapping[str, Any]],
    *,
    environ: Mapping[str, str] | None = None,
) -> BulkReport:
    """Create VM entitlements for many configs at once. Spends FortiFlex points.

    Each spec names its config by ``alias`` (env, see :mod:`pyfortiflex.tokens`) or
    by ``config`` (id or exact name), and may set ``count`` (default 1),
    ``description``, ``end_date`` and ``folder_path``. Value per item: the created
    entitlements as returned by FortiFlex."""
    index = _ConfigIndex(client)

    def create(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
        if spec.get("alias"):
            config_id = alias_config_id(str(spec["alias"]), environ)
        elif spec.get("config") is not None:
            config_id = index.resolve(spec["config"])
        else:
            raise FlexError("spec needs an 'alias' or a 'config'")
        count = int(spec.get("count", 1))
        if count < 1:
            raise FlexError(f"count must be at least 1, got {count}")
        kwargs: dict[str, Any] = {"count": count}
        if spec.get("description") is not None:
            kwargs["description"] = str(spec["description"])
        if spec.get("end_date"):
            kwargs["end_date"] = str(spec["end_date"])
        if spec.get("folder_path"):
            kwargs["folder_path"] = str(spec["folder_path"])
        return [dict(e) for e in client.create_vm_entitlements(config_id, **kwargs)]

    return run_batch(
        (str(spec.get("alias") or spec.get("config") or f"spec {i + 1}"), partial(create, spec))
        for i, spec in enumerate(specs)
    )


def _each_serial(serials: Iterable[str], action: Callable[[str], Any]) -> BulkReport:
    return run_batch((s, partial(action, s)) for s in _unique(serials))


def stop_entitlements_bulk(client: FortiFlexClient, serials: Iterable[str]) -> BulkReport:
    """Stop entitlements. A VM still licensed by a stopped serial loses its license."""
    return _each_serial(
        serials,
        lambda s: [dict(e) for e in client.stop_entitlement(_require_serial(s))],
    )


def reactivate_entitlements_bulk(client: FortiFlexClient, serials: Iterable[str]) -> BulkReport:
    return _each_serial(
        serials,
        lambda s: [dict(e) for e in client.reactivate_entitlement(_require_serial(s))],
    )


def regenerate_tokens_bulk(client: FortiFlexClient, serials: Iterable[str]) -> BulkReport:
    """A fresh single-use token per serial (value). Each call invalidates that serial's
    previous token."""
    return _each_serial(serials, lambda s: client.regenerate_token(_require_serial(s)))


__all__ = [
    "BulkReport",
    "ItemResult",
    "create_vm_entitlements_bulk",
    "reactivate_entitlements_bulk",
    "regenerate_tokens_bulk",
    "run_batch",
    "stop_entitlements_bulk",
]
