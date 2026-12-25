# flex_cleanup.py

Finds every FortiFlex license on your account that none of your instances use,
stops it, and decommissions its asset in Asset Management. Your instances are the
Fabric Studio devices on the Evoke pods you list, plus every EC2, Azure and OCI VM
your cloud logins on this machine can see. The default run only reads.

```bash
pip install pyfortiflex requests boto3 azure-identity azure-mgmt-compute azure-mgmt-resource oci
export FORTIFLEX_USER=...  FORTIFLEX_PASS=...      # FortiCloud IAM API user (FortiFlex + Asset Management)
export FABRICSTUDIO_USERNAME=admin                 # password: FABRICSTUDIO_PASSWORD, ~/.fabric_studio,
                                                   # or the Keychain item named in FABRICSTUDIO_KEYCHAIN_SERVICE (account = pod)
# pods.txt: one Evoke Fabric Studio pod per line
# AWS: default profile or --aws-profile; Azure: az login; OCI: ~/.oci/config

# 1. read-only listing
python flex_cleanup.py --fs-hosts-file pods.txt --json flex.json
python flex_cleanup.py --fs-hosts-file pods.txt --clouds aws,azure   # skip a cloud you don't use

# 2. the plan (still changes nothing)
python flex_cleanup.py --fs-hosts-file pods.txt --stop --decommission --keep keep.json

# 3. do it: every unused license, or named serials only
python flex_cleanup.py --fs-hosts-file pods.txt --stop --decommission --keep keep.json --yes
python flex_cleanup.py --fs-hosts-file pods.txt --stop --decommission --keep keep.json --serial FGVMXXXX --yes
```

## The keep list

`--stop` and `--decommission` refuse to run without a keep list (`--keep FILE` or
`FLEX_KEEP_FILE`). Nothing on it is ever stopped or decommissioned, whatever the
verdict, and naming a kept serial with `--serial` is refused. A stopped license can
be reactivated; one whose asset was decommissioned may not be.

```json
{
  "must_read": ["pod-a.example.net"],
  "keep": [
    {"why": "home lab", "serial": "FSRVMXXXXXXXXXXX"},
    {"why": "demo pod", "pod": "pod-a.example.net"},
    {"why": "HA lab", "fabric": "ha-lab"},
    {"why": "workshop", "config": "workshop-fgt"},
    {"why": "customer pilot", "description": "pilot"}
  ]
}
```

- Every rule needs a `why`. A rule with several fields matches only when all do.
- `pod` and `fabric` match the license's description and the device that holds it.
  `config` is a FortiFlex configuration name or id.
- `must_read`: pods a `--yes` run has to read first. If one is unreachable, nothing changes.
- A misspelled field, an empty value or an empty list is an error, not a skipped rule.
- The file names your labs, so keep it out of public repositories.

## Verdicts

A license counts as used when an instance's record holds its serial or current
token (Fabric Studio device JSON, EC2 tags + user data, Azure tags + userData,
OCI tags + metadata), when it is a Fabric Studio `API:<uuid>` license whose uuid
a device has, or when its description names an instance.

Verdicts: KEEP, IN_USE, DEVICE_OFF, NEVER_USED, ORPHANED, UNCLAIMED, REVIEW,
STOPPED/EXPIRED/PENDING. `--stop` touches NEVER_USED, ORPHANED and UNCLAIMED
(DEVICE_OFF with `--include-device-off`). REVIEW covers hardware or cloud-service
licenses (FortiEDR, FortiSASE ...), anything a pod or cloud that failed to read
could be holding, and `API:<uuid>` licenses no device holds (that uuid is the same on
every license Fabric Studio makes); those are stopped only when named with `--serial`.
`--decommission` only acts on serials whose entitlement is STOPPED.

## Serials read from the devices

Fabric Studio's device records rarely hold the license serial, so running
devices can look unlicensed. Read each running Fortinet device's own serial
(for example `get system status` on FortiGate, FortiManager, FortiAnalyzer) and
pass the results with `--device-serials serials.json`:

```json
[{"pod": "pod-a.example.net", "fabric": "lab", "device": "fgt1",
  "serial": "Serial-Number: FGVMXXXXXXXXXXXX"}]
```

`serial` can be the serial or the raw output it was read from. A license whose
serial a device reports is IN_USE, whatever else the listing says.

The listing also names running Fortinet VMs that matched no license. A license
pasted in by hand after boot leaves nothing the cloud API can see, so check that
list before stopping UNCLAIMED licenses.

Org-scope API users add `--account-id` (or `FORTICLOUD_ACCOUNT_ID`); it goes to FortiFlex and Asset Management.
Tests (offline, no network): `pytest test_flex_cleanup.py`
