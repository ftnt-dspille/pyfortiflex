"""pyfortiflex -- FortiFlex v2 API client and per-node entitlement allocation."""

from .allocation import (
    MintResult,
    is_owned,
    mint_token,
    owner_description,
    reset_reservations,
    token_used,
)
from .bulk import (
    BulkReport,
    ItemResult,
    create_vm_entitlements_bulk,
    reactivate_entitlements_bulk,
    regenerate_tokens_bulk,
    stop_entitlements_bulk,
)
from .catalog import (
    PRODUCT_CODES,
    ParamSpec,
    ProductSpec,
    build_parameters,
    create_config_for_product,
    describe_product,
    product_spec,
    update_config_values,
)
from .client import (
    API_URL,
    AUTH_URL,
    FlexError,
    FortiFlexClient,
    config_id_of,
    credentials_from_env,
    match_config,
)
from .products import PRODUCT_FAMILIES, config_matches, family_for, single_active_config
from .tokens import TokenResult, config_aliases, token_for_alias
from .types import Config, Entitlement, Group, ProductType, Program

__all__ = [
    "API_URL",
    "AUTH_URL",
    "PRODUCT_CODES",
    "PRODUCT_FAMILIES",
    "BulkReport",
    "Config",
    "Entitlement",
    "FlexError",
    "FortiFlexClient",
    "Group",
    "ItemResult",
    "MintResult",
    "ParamSpec",
    "ProductSpec",
    "ProductType",
    "Program",
    "TokenResult",
    "build_parameters",
    "config_aliases",
    "config_id_of",
    "config_matches",
    "create_config_for_product",
    "create_vm_entitlements_bulk",
    "credentials_from_env",
    "describe_product",
    "family_for",
    "is_owned",
    "match_config",
    "mint_token",
    "owner_description",
    "product_spec",
    "reactivate_entitlements_bulk",
    "regenerate_tokens_bulk",
    "reset_reservations",
    "single_active_config",
    "stop_entitlements_bulk",
    "token_for_alias",
    "token_used",
    "update_config_values",
]
