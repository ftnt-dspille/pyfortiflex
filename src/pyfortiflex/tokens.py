"""Token by alias: the ``flextoken <type>`` flow as a library call.

An alias (``soar-ent``, ``fgt``, ``fmg``...) names a config through an environment
variable: ``FORTIFLEX_CONFIG_<ALIAS>=<configId>``, with dashes turned into
underscores and upper-cased (``soar-ent`` -> ``FORTIFLEX_CONFIG_SOAR_ENT``).
That is the same mapping the legacy ``flextoken`` script uses, so one env file
serves both.

:func:`token_for_alias` returns a single-use VM token. With a ``tag`` it reuses
the entitlement already tagged with it (matched exactly, or as ``tag (date)``,
the form the old script wrote) and regenerates that entitlement's token. Without a
match it creates a new VM entitlement, which spends FortiFlex points.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from .client import FlexError, FortiFlexClient
from .types import Entitlement

CONFIG_ENV_PREFIX = "FORTIFLEX_CONFIG_"


def normalize_alias(alias: str) -> str:
    return alias.strip().lower().replace("_", "-")


def config_aliases(environ: Mapping[str, str] | None = None) -> dict[str, int]:
    """Every ``FORTIFLEX_CONFIG_<ALIAS>`` env var holding a numeric config id."""
    env = os.environ if environ is None else environ
    return {
        normalize_alias(key[len(CONFIG_ENV_PREFIX) :]): int(value)
        for key, value in env.items()
        if key.startswith(CONFIG_ENV_PREFIX) and value.strip().isdigit()
    }


def alias_config_id(alias: str, environ: Mapping[str, str] | None = None) -> int:
    aliases = config_aliases(environ)
    key = normalize_alias(alias)
    if key not in aliases:
        known = ", ".join(sorted(aliases)) or "(none set)"
        raise FlexError(
            f"unknown FortiFlex token alias {alias!r}; set {CONFIG_ENV_PREFIX}"
            f"{key.replace('-', '_').upper()}=<configId>. Known: {known}"
        )
    return aliases[key]


@dataclass
class TokenResult:
    alias: str
    config_id: int
    serial_number: str
    token: str
    created: bool  # True when a new entitlement was bought (spent points)
    description: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _is_tagged(ent: Entitlement, tag: str) -> bool:
    desc = str(ent.get("description") or "").strip()
    return desc == tag or desc.startswith(f"{tag} (")


def token_for_alias(
    client: FortiFlexClient,
    alias: str,
    *,
    tag: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> TokenResult:
    """A single-use VM token for the config behind ``alias``. See the module docstring
    for the reuse rule; a STOPPED entitlement is never reused."""
    config_id = alias_config_id(alias, environ)
    tag = (tag or "").strip() or None
    if tag:
        for ent in client.entitlements(config_id=config_id):
            serial = str(ent.get("serialNumber") or "").strip()
            if not serial or str(ent.get("status") or "").upper() == "STOPPED":
                continue
            if _is_tagged(ent, tag):
                token = client.regenerate_token(serial)
                return TokenResult(alias, config_id, serial, token, False, tag)

    created = client.create_vm_entitlements(config_id, description=tag or "")
    serial = str((created[0].get("serialNumber") if created else "") or "").strip()
    if not serial:
        raise FlexError(f"FortiFlex created no entitlement for alias {alias!r}")
    token = str(created[0].get("token") or "") or client.regenerate_token(serial)
    return TokenResult(alias, config_id, serial, token, True, tag or "")
