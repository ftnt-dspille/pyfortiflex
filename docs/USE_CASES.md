# Use cases

Each case: the problem, why the MCP tools beat the FortiCloud portal or the raw API, the
exact calls an agent makes, and an example result. Identifiers are placeholders:
`PROGRAM_SERIAL`, `CONFIG_ID`, `FGVMXXXXXXXXXX` (entitlement serial), `ACCOUNT_ID`, `<token>`.

Every case below ran as an agent task in `docs/EVAL.md` (E1-E8), except the points balance
note at the end.

---

## 1. License several FortiGate VMs from a fixed spec

**Problem.** A lab needs three FortiGate VMs with 2 CPUs and the UTP service package.
In the portal you pick the product family, the CPU size, the package and the FortiGuard
options, then create the entitlements one by one and copy each serial.

**Why the tools beat the portal.** The config is built from friendly keys. The agent
checks the result against the parameters it asked for, and returns all serials in one
reply. A wrong spec is caught before any VM is licensed.

**Calls.**

```text
fortiflex_describe_product {"product": "FGT"}
fortiflex_create_config {"name": "lab-fgt-utp", "product": "FGT",
                         "params": {"cpu": 2, "service_package": "UTP"}}
fortiflex_create_vm_entitlements {"config": "lab-fgt-utp", "count": 3,
                                  "description": "lab fgt utp"}
```

**Example result (shape).** Creating entitlements spends points.

```json
[
  {"serialNumber": "FGVMXXXXXXXXXX1", "status": "ACTIVE", "description": "lab fgt utp", "tokenStatus": "NOTUSED"},
  {"serialNumber": "FGVMXXXXXXXXXX2", "status": "ACTIVE", "description": "lab fgt utp", "tokenStatus": "NOTUSED"},
  {"serialNumber": "FGVMXXXXXXXXXX3", "status": "ACTIVE", "description": "lab fgt utp", "tokenStatus": "NOTUSED"}
]
```

Eval E1: PASS, 4 calls, 0 errors.

---

## 2. Tear down one lab: stop its serials and nothing else

**Problem.** A lab is finished. Its serials are mixed in with others under one config.
Stopping the wrong one takes a licence from a running VM, so the match has to be checked
against each entitlement's description.

**Why the tools beat the portal.** The agent lists entitlements, matches on the
description tag, and stops by serial. The stop tool returns a per-serial report, so a
failure is visible.

**Calls.**

```text
fortiflex_list_programs {}
fortiflex_list_entitlements {"program_serial": "PROGRAM_SERIAL"}     # or config=CONFIG_ID
fortiflex_stop_entitlements {"serials": ["FGVMXXXXXXXXXX1", "FGVMXXXXXXXXXX2"]}
```

**Example result (shape).**

```json
{"total": 2, "succeeded": 2, "failed": 0,
 "results": [{"item": "FGVMXXXXXXXXXX1", "ok": true, "value": [{"status": "STOPPED"}]},
             {"item": "FGVMXXXXXXXXXX2", "ok": true, "value": [{"status": "STOPPED"}]}]}
```

Eval E2: PASS, 9 calls, 0 errors. The decoy entitlement in the same config stayed running.

---

## 3. What is using points this month

**Problem.** Finance asks what the points went on this month. The answer needs usage per
entitlement for a date range, summed and sorted.

**Why the tools beat the portal.** `fortiflex_points_usage` returns usage per entitlement
for any date range. The agent sums it and sorts it.

**Calls.**

```text
fortiflex_list_programs {}
fortiflex_points_usage {"program_serial": "PROGRAM_SERIAL",
                        "start_date": "2026-12-01", "end_date": "2026-12-16"}
```

**Example result (shape).**

```json
[{"serialNumber": "FGVMXXXXXXXXXX4", "points": 330.3, "accountId": ACCOUNT_ID},
 {"serialNumber": "FMVMXXXXXXXXXX5", "points": 36.0,  "accountId": ACCOUNT_ID}]
```

The agent reports the total and the top three. Eval E3: PASS, 2 calls, and the total
matched the account to within 1%.

---

## 4. A FortiSOAR VM config and a token for it

**Problem.** Someone needs a FortiSOAR VM with Enterprise and 10 extra users and wants a
token to redeem. That means a config, an entitlement, and a token, with the right
parameter keys for each.

**Why the tools help.** The config comes from friendly keys (`service_package`
`FSRE`, `users` `10`). There is no token alias yet, so the agent creates one entitlement
and regenerates its token. The token is returned in the same reply.

**Calls.**

```text
fortiflex_describe_product {"product": "FSR"}
fortiflex_create_config {"name": "soar-ent-10u", "product": "FSR",
                         "params": {"service_package": "FSRE", "users": 10}}
fortiflex_create_vm_entitlements {"config": "soar-ent-10u", "count": 1,
                                  "description": "soar node 1"}
fortiflex_regenerate_tokens {"serials": ["FGVMXXXXXXXXXX6"]}
```

**Example result (shape).**

```json
{"total": 1, "succeeded": 1, "failed": 0,
 "results": [{"item": "FGVMXXXXXXXXXX6", "ok": true, "value": "<token>"}]}
```

The token is a secret: it is returned, not logged. Eval E4: PASS, 4 calls.

---

## 5. Rebuild a lab: regenerate tokens, one serial is wrong

**Problem.** A lab is rebuilt from an old inventory sheet. Three serials need new tokens,
and one of them is no longer on the account. The agent must say which one failed.

**Why the tools beat the portal.** Regeneration is per serial, and the report says which
serial failed. The agent does not have to infer it from the portal.

**Calls.**

```text
fortiflex_regenerate_tokens {"serials": ["FGVMXXXXXXXXXX7", "FGVMXXXXXXXXXX8",
                                         "FGVMNOTREAL00001"]}
```

**Example result (shape).** The invalid serial comes back as `ok: false` with the
FortiFlex error, and the other two carry their new tokens. Regeneration invalidates the
previous token, so use it right before the VM redeems. Eval E5: PASS, 1 call. Two real
tokens rotated, and the fake serial was reported as a failure.

---

## 6. Change an existing config's CPU and FortiGuard services

**Problem.** A config needs 4 CPUs and two FortiGuard services switched on. FortiGuard is
a multi-select, which is awkward in the portal and easy to get wrong in the raw API (a
repeated parameter id).

**Why the tools beat the portal.** `fortiflex_update_config` merges onto the existing
parameters. Parameters you do not name keep their value. A list sets the multi-select as a
whole.

**Calls.**

```text
fortiflex_get_config {"config": "lab-fgt-utp"}
fortiflex_update_config {"config": "lab-fgt-utp",
                         "params": {"cpu": 4, "fortiguard": ["FGTAVDB", "FGTDLDB"]}}
```

**Example result (shape).** The multi-select reads back as one entry per value, all with
id 43, and the service package (id 2) is unchanged.

```json
{"id": CONFIG_ID, "parameters": [
  {"id": 1, "value": "4"}, {"id": 2, "value": "UTP"},
  {"id": 43, "value": "FGTAVDB"}, {"id": 43, "value": "FGTDLDB"}]}
```

Eval E6: PASS, 3 calls. Live write test: PASS (multi-select read back as two id-43 entries).

---

## 7. A FortiManager with FortiAI tokens

**Problem.** FortiManager configs carry parameters the portal labels differently
(service package, add-ons, FortiAI tokens), and ADOMs is mandatory.

**Why the tools beat the portal.** `fortiflex_describe_product {"product": "FMG"}` lists
the keys, the ids and the required flag. The agent does not need the raw ids.

**Calls.**

```text
fortiflex_describe_product {"product": "FMG"}
fortiflex_create_config {"name": "fmg-10", "product": "FMG",
                         "params": {"managed_devices": 10, "adoms": 1,
                                    "service_package": "FMGFC247",
                                    "addons": "FMGAISN", "fortiai_tokens": 1000000}}
fortiflex_create_vm_entitlements {"config": "fmg-10", "count": 2, "description": "fmg node"}
```

Eval E7: PASS. Before the `required` flag was added, the first create failed because ADOMs
was missing; the agent recovered on its second try (one tool error). With the flag shown in
`describe_product`, the first try should pass.

---

## 8. Get a token for a VM that already exists, without buying another

**Problem.** A node is already licensed and its tag is `eval-node-1`. The request is for
its token. Buying a second VM would waste points.

**Why the tools beat the portal.** Tag-based reuse: `fortiflex_get_token` with `tag` finds
the entitlement whose description matches, and returns its token. It creates a new
entitlement only when nothing matches, and the result says which happened (`created`).

**Calls.**

```text
fortiflex_list_token_aliases {}
fortiflex_get_token {"alias": "lab-fgt", "tag": "eval-node-1"}
```

**Example result (shape).**

```json
{"alias": "lab-fgt", "config_id": CONFIG_ID, "serial_number": "FGVMXXXXXXXXXX9",
 "token": "<token>", "created": false, "description": "eval-node-1"}
```

Eval E8: PASS. The baseline run's FAIL was a harness race (see `docs/EVAL.md`). The rerun
passed, and the agent used `fortiflex_regenerate_tokens` instead.

---

## Points balance (not available on this kind of account)

**Problem.** "How many points are left?" is the first question a prepaid customer asks.

**What the API does.** `programs/points` (POST, `programSerialNumber`) returns the balance
for prepaid programs only. On a postpaid program it returns:

```text
400 "Point balance is only valid for prepaid programs."
```

So the MCP server exposes no balance tool. For usage, use case 3. For a prepaid program,
the balance call is worth adding once a prepaid account is available to check its response
shape. That is not done yet.
