# pyfortiflex

Python client for the **FortiFlex v2 API**, plus safe per-node entitlement
allocation for labs that license many VMs from one config.

```python
from pyfortiflex import FortiFlexClient, mint_token, owner_description

flex = FortiFlexClient.from_env()  # FORTIFLEX_USER / FORTIFLEX_PASS (IAM API user)
owner = owner_description("soar-801-validate", "soar801", "fabric-pod.example.com")
result = mint_token(flex, 12345, owner)  # config id or name
result.serial_number, result.token  # redeem the token on the VM
```

## Why allocation needs care

A FortiFlex entitlement is single-occupancy: the VM that redeems its token owns
the serial. Hand two VMs the same serial and the second is blocked (FortiSOAR
reports `FSR-Auth-018: License is detected as duplicate`).

`mint_token` records ownership in the entitlement's description
(`fabric <fabric> node <node> pod <pod>`) and allocates in this order:

1. the entitlement this owner already holds, so a re-run keeps its serial;
2. this owner's stopped entitlement, reactivated;
3. an active entitlement nobody owns **and whose token was never redeemed**;
4. an unowned stopped entitlement, reactivated;
5. a new entitlement (it can take ~30 min to turn active).

Tokens are single-use and consumed even by a failed redeem, so mint once per
redeem attempt. Repeat calls reuse the same serial.

## Client coverage

Programs; configs (list, get, resolve by name, create, update, enable, disable);
entitlements (list, create VM / hardware, update, stop, reactivate, transfer,
regenerate token, points); groups (list, next token). Product-family helpers
(`single_active_config`, `config_matches`) pick or check a config for a product
code such as `FGT` or `SOAR`.

Applying a token to a device (FortiGate, FortiManager, FortiSOAR) is the
consumer's job: pyfsr's `system.deploy_flex_license` for FortiSOAR,
fabric_studio_core for Fabric Studio VMs.

## Configs from friendly names

```python
from pyfortiflex import FortiFlexClient, create_config_for_product, describe_product

flex = FortiFlexClient.from_env()
describe_product("FSR")  # keys (service_package, users, addons), ids, allowed values
create_config_for_product(flex, "soar-lab", "FSR", {"service_package": "FSRE", "users": 4})
```

Values take the code (`ENT`) or its description (`Enterprise Edition`). A list
sets a multi-select. Anything outside the catalog goes through `raw=[{"id": 43,
"value": "FGTAVDB"}]`. `update_config_values` sets the parameter ids you name and
keeps the rest.

## Token by alias

`FORTIFLEX_CONFIG_<ALIAS>=<configId>` in the environment names a config (the
`flextoken` mapping: `soar-ent` -> `FORTIFLEX_CONFIG_SOAR_ENT`).

```python
from pyfortiflex import token_for_alias

token_for_alias(flex, "soar-ent", tag="soar-801 node1")
```

With a `tag` it reuses the entitlement whose description is the tag (or `tag (date)`)
and regenerates its token. Otherwise it creates one VM entitlement, which spends points.

## Bulk operations

Each item runs even when an earlier one fails. The result is a `BulkReport` with
per-item `ok`, `value` or `error`, and it is never raised mid-batch.

```python
from pyfortiflex import (
    create_vm_entitlements_bulk,
    regenerate_tokens_bulk,
    stop_entitlements_bulk,
)

report = create_vm_entitlements_bulk(
    flex,
    [
        {"alias": "soar-ent", "count": 2, "description": "fabric soar lab"},
        {"config": "FGT Lab", "count": 1},
    ],
)
report.as_dict()  # {"total": 2, "succeeded": 2, "failed": 0, "results": [...]}
stop_entitlements_bulk(flex, ["FGVMxxxx", "FGVMyyyy"])
regenerate_tokens_bulk(flex, ["FGVMxxxx"])  # invalidates the previous token
```

## MCP server

`pyfortiflex-mcp` serves the client over stdio (install with the `mcp` extra).
Tools: list programs, configs and entitlements, describe a product, list token
aliases, points usage, create and update configs, create VM entitlements (single
and bulk), get a token by alias, stop, reactivate and regenerate tokens. Tools that
spend points or invalidate tokens are marked in their descriptions and by the
`destructiveHint` annotation. There is no confirm argument.

```bash
pip install "pyfortiflex[mcp]"
claude mcp add fortiflex \
  -e FORTIFLEX_USER=<api-user-id> -e FORTIFLEX_PASS=<password> \
  -e FORTIFLEX_CONFIG_SOAR_ENT=<configId> \
  -- pyfortiflex-mcp
```

`FORTIFLEX_API_ID` / `FORTIFLEX_PASSWORD` work in place of `FORTIFLEX_USER` /
`FORTIFLEX_PASS`. The MCP SDK is pinned to the 1.x line (`mcp>=1.2,<2`).

## Tests

```bash
uv venv && uv pip install -e ".[test,typecheck]"
.venv/bin/python -m pytest          # offline: every endpoint + allocation rule, 100% line coverage
.venv/bin/mypy src                  # strict
```

Live checks against the real API are opt-in and **read-only** (programs, configs,
entitlements, groups -- they verify the payload fields allocation depends on):

```bash
FORTIFLEX_LIVE=1 FORTIFLEX_USER=... FORTIFLEX_PASS=... .venv/bin/python -m pytest tests/live -v
```

Token regeneration, entitlement creation and stop/reactivate/transfer are never
run live: they invalidate tokens, consume points or move licenses.
