#!/usr/bin/env python3
"""Find FortiFlex licenses that none of your instances use, stop them, and
decommission their assets in FortiCloud Asset Management.

"Your instances" are every Fabric Studio device on the pods you list, plus every
EC2, Azure and OCI VM the cloud credentials on this machine can see. A license
none of them holds is unused; that is the rule for stopping.

The default run only reads. It prints every FortiFlex entitlement, which
instance (if any) holds it, a verdict with the reason, the points it burned
recently, and its Asset Management entry. It also lists running Fortinet VMs
that matched no license, because a license applied by hand leaves no trace the
cloud API can see. Nothing changes unless you pass --stop / --decommission AND
--yes.

How a license is matched to an instance
---------------------------------------
Serials read from the devices themselves (--device-serials) count first and
most. Every string in the instance's record is searched for the entitlement's serial
and current token: Fabric Studio device JSON; EC2 tags + user data; Azure tags +
userData; OCI tags + metadata (user_data decoded). A Fabric Studio-made
description ``API:<uuid>`` is matched on the uuid. A description that names an
instance id or Name tag counts too (a weak match, but it only ever keeps a
license). pyfortiflex owner descriptions (``fabric X node Y pod Z``) are matched
on the pod.

The keep list
-------------
``--keep FILE`` (or FLEX_KEEP_FILE) names what must never be stopped or
decommissioned. It wins over every verdict and over --serial, and --stop and
--decommission refuse to run without one. See the README for the format.

Verdicts
--------
KEEP          on the keep list. Never stopped, never decommissioned.
IN_USE        ACTIVE and held by an instance that is not known to be off.
DEVICE_OFF    ACTIVE, held only by stopped / deallocated / uninstalled instances.
NEVER_USED    ACTIVE, token never redeemed, nothing holds it.
ORPHANED      ACTIVE, points at a Fabric Studio device or pod that no longer has it.
UNCLAIMED     ACTIVE, redeemed, and no instance anywhere this run read holds it.
REVIEW        ACTIVE but can't be judged safely: a hardware or cloud-service
              license (FortiEDR, FortiSASE ...), a pod or cloud this run could
              not read. Stopped only when named with --serial.
STOPPED / EXPIRED / PENDING   not billing (or not yet); left alone.

--stop stops NEVER_USED, ORPHANED and UNCLAIMED (+ DEVICE_OFF with
--include-device-off), or only the serials named with --serial.
--decommission decommissions the Asset Management product of every acted-on
entitlement that is STOPPED. An ACTIVE serial is never decommissioned.

Credentials
-----------
FortiFlex + Asset Management: one FortiCloud IAM API user with both
permissions, FORTIFLEX_USER / FORTIFLEX_PASS. Org-scope users add --account-id
(used for FortiFlex and Asset Management calls alike).
Fabric Studio: FABRICSTUDIO_USERNAME / FABRICSTUDIO_PASSWORD, ~/.fabric_studio
([default] or a [<host>] section), or a macOS Keychain item named by
FABRICSTUDIO_KEYCHAIN_SERVICE (account = host). Hosts: --fs-host (repeat), --fs-hosts-file, FABRICSTUDIO_HOSTS.
AWS: boto3 default chain, or --aws-profile (repeat). Every enabled region.
Azure: DefaultAzureCredential (az login). Every subscription it can list.
OCI: ~/.oci/config, --oci-profile (repeat). Every subscribed region and compartment.

pip install pyfortiflex requests [boto3] [azure-identity azure-mgmt-compute azure-mgmt-resource] [oci]
"""

from __future__ import annotations

import argparse
import base64
import configparser
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Iterable

import requests
import urllib3

try:
    from pyfortiflex import FortiFlexClient
except ImportError:  # pragma: no cover
    sys.exit("pip install pyfortiflex  (the FortiFlex client this script uses)")

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

OWNER_RX = re.compile(r"^fabric (\S+) node (\S+)(?: pod (\S+))?$")
FS_API_RX = re.compile(r"^API:(\S+)$")
ASSET_AUTH = "https://customerapiauth.fortinet.com/api/v1/oauth/token/"
ASSET_API = "https://support.fortinet.com/ES/api/registration/v3"
OFF_STATES = {"stopped", "stop", "stopping", "off", "poweroff", "powered_off", "shutdown",
              "shutoff", "halted", "uninstalled", "not_installed", "down", "deallocated",
              "deallocating", "terminated"}
STOPPABLE = {"NEVER_USED", "ORPHANED", "UNCLAIMED"}
# Fabric Studio vm_type codes of products FortiFlex licenses.
FORTI_CODES = {"FGT", "FMG", "FAZ", "SOAR", "FSR", "FWB", "FML", "FAC", "FAD", "FPX",
               "FNAC", "FSA", "FPC", "FSM", "FDD", "FTS"}


# ── Instances ───────────────────────────────────────────────────────────────
@dataclass
class Device:
    source: str          # fabric-studio | aws | azure | oci
    where: str           # pod host, AWS account/region, Azure subscription, OCI region
    group: str           # fabric, VPC, resource group, compartment
    name: str
    kind: str            # vm_type / image name
    state: str
    ident: str = ""      # instance id / resource id
    is_fortinet: bool = False
    blob: str = field(repr=False, default="")

    @property
    def label(self) -> str:
        return f"{self.source}:{self.where} / {self.group} / {self.name}"

    @property
    def is_off(self) -> bool:
        s = self.state.lower().replace(" ", "_")
        return s in OFF_STATES or s.split("/")[-1] in OFF_STATES  # Azure "PowerState/deallocated"


def _strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, (list, tuple, set)):
        for v in obj:
            yield from _strings(v)
    elif obj is not None and not isinstance(obj, bool):
        yield str(obj)


def _b64(s: Any) -> str:
    if not s:
        return ""
    try:
        return base64.b64decode(str(s), validate=True).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 -- not base64: keep it as is
        return str(s)


def _blob(*parts: Any) -> str:
    return " ".join(_strings(list(parts)))


# ── Fabric Studio ───────────────────────────────────────────────────────────
class FabricStudio:
    """Session login with the FortiPoC CSRF cookie, as in fabric_studio_client.py."""

    def __init__(self, host: str, username: str, password: str, timeout: float = 30):
        self.host = host
        base = host if host.startswith(("http://", "https://")) else f"https://{host}"
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.verify = False
        self.timeout = timeout
        self._login(username, password)

    def _csrf(self) -> str | None:
        return next((c.value for c in self.s.cookies if c.name == "fortipoc-csrftoken"), None)

    def _req(self, method: str, path: str, **kw: Any) -> requests.Response:
        headers = {"Referer": f"{self.base}/", "Accept": "application/json"}
        if tok := self._csrf():
            headers["X-FortiPoC-CSRFToken"] = tok
        return self.s.request(method, f"{self.base}/{path.lstrip('/')}",
                              headers=headers, timeout=self.timeout, **kw)

    def _login(self, username: str, password: str) -> None:
        self._req("GET", "api/v1/session/check")
        r = self._req("POST", "api/v1/session/open",
                      json={"username": username, "password": password})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"login failed (HTTP {r.status_code})")

    def objects(self, path: str) -> list[dict[str, Any]]:
        r = self._req("GET", path)
        if r.status_code != 200:
            return []
        obj = (r.json() or {}).get("object", [])
        return obj if isinstance(obj, list) else [obj]

    def close(self) -> None:
        try:
            self._req("POST", "api/v1/session/close")
        except requests.RequestException:
            pass


def _state_of(dev: dict[str, Any]) -> str:
    for key in ("state", "status", "power_state", "run_state", "vm_state"):
        v = dev.get(key)
        if isinstance(v, str) and v:
            return v
        if isinstance(v, dict):
            for k2 in ("name", "state", "value"):
                if isinstance(v.get(k2), str):
                    return v[k2]
    if isinstance(dev.get("running"), bool):
        return "running" if dev["running"] else "stopped"
    return "unknown"


def collect_devices(fs: FabricStudio) -> list[Device]:
    """Runtime devices (installed) merged with model devices (defined)."""
    fabric_names: dict[Any, str] = {}
    for path in ("api/v1/runtime/fabric", "api/v1/model/fabric"):
        for f in fs.objects(path):
            fabric_names.setdefault(f.get("id"), str(f.get("name") or f.get("id")))
    by_key: dict[tuple[Any, str], Device] = {}
    for path in ("api/v1/runtime/device", "api/v1/model/device"):
        for d in fs.objects(path):
            fab = d.get("fabric")
            fab_id = fab.get("id") if isinstance(fab, dict) else fab
            name = str(d.get("name") or (d.get("parameters") or {}).get("name") or d.get("id"))
            key = (fab_id, name)
            if key in by_key:
                by_key[key].blob += " " + _blob(d)
                if by_key[key].state == "unknown":
                    by_key[key].state = _state_of(d)
                continue
            vm_type = str(d.get("vm_type") or d.get("type") or "")
            by_key[key] = Device(
                source="fabric-studio", where=_norm_host(fs.host),
                group=fabric_names.get(fab_id, str(fab_id)), name=name, kind=vm_type,
                state=_state_of(d) if "runtime" in path else "not installed",
                ident=str(d.get("id") or ""), is_fortinet=vm_type.upper() in FORTI_CODES,
                blob=_blob(d),
            )
    return list(by_key.values())


def fs_credentials(host: str) -> tuple[str, str] | None:
    user, pw = os.environ.get("FABRICSTUDIO_USERNAME"), os.environ.get("FABRICSTUDIO_PASSWORD")
    if user and pw:
        return user, pw
    cfg_path = os.path.expanduser("~/.fabric_studio")
    if os.path.exists(cfg_path):
        cp = configparser.ConfigParser()
        cp.read(cfg_path)
        for section in (host, "default"):
            if cp.has_section(section) and cp[section].get("username") and cp[section].get("password"):
                return cp[section]["username"], cp[section]["password"]
    service = os.environ.get("FABRICSTUDIO_KEYCHAIN_SERVICE")
    if sys.platform == "darwin" and service:
        try:
            pw = subprocess.run(
                ["security", "find-generic-password", "-s", service, "-a", host, "-w"],
                capture_output=True, text=True, timeout=10, check=True,
            ).stdout.strip()
            if pw:
                return os.environ.get("FABRICSTUDIO_USERNAME", "admin"), pw
        except (subprocess.SubprocessError, OSError):
            pass
    return None


# ── Clouds (read-only calls only) ───────────────────────────────────────────
def collect_aws(profiles: list[str]) -> list[Device]:
    import boto3  # noqa: PLC0415

    out: list[Device] = []
    for profile in profiles or [None]:
        sess = boto3.Session(profile_name=profile) if profile else boto3.Session()
        account = sess.client("sts").get_caller_identity()["Account"]
        regions = [r["RegionName"] for r in
                   sess.client("ec2", region_name="us-east-1").describe_regions()["Regions"]]
        for region in regions:
            ec2 = sess.client("ec2", region_name=region)
            insts = [i for page in ec2.get_paginator("describe_instances").paginate()
                     for r in page["Reservations"] for i in r["Instances"]]
            insts = [i for i in insts if i["State"]["Name"] != "terminated"]
            if not insts:
                continue
            names: dict[str, str] = {}
            for ami in sorted({i["ImageId"] for i in insts if i.get("ImageId")}):
                try:  # one at a time: a deregistered AMI fails a whole batch
                    img = ec2.describe_images(ImageIds=[ami])["Images"]
                    names[ami] = (img[0].get("Name") or img[0].get("Description") or "") if img else ""
                except Exception:  # noqa: BLE001
                    names[ami] = ""
            for i in insts:
                try:
                    ud = ec2.describe_instance_attribute(
                        InstanceId=i["InstanceId"], Attribute="userData")
                    user_data = _b64((ud.get("UserData") or {}).get("Value"))
                except Exception:  # noqa: BLE001
                    user_data = ""
                tags = {t["Key"]: t["Value"] for t in i.get("Tags", [])}
                image = names.get(i.get("ImageId", ""), "")
                out.append(Device(
                    source="aws", where=f"{account}/{region}", group=i.get("VpcId", ""),
                    name=tags.get("Name", i["InstanceId"]), kind=image or i.get("ImageId", ""),
                    state=i["State"]["Name"], ident=i["InstanceId"],
                    is_fortinet="forti" in (image + " " + " ".join(tags.values())).lower(),
                    blob=_blob(tags, user_data, i.get("ImageId"), i["InstanceId"]),
                ))
    return out


def collect_azure() -> list[Device]:
    from azure.identity import DefaultAzureCredential  # noqa: PLC0415
    from azure.mgmt.compute import ComputeManagementClient  # noqa: PLC0415
    try:
        from azure.mgmt.resource import SubscriptionClient  # noqa: PLC0415
    except ImportError:  # azure-mgmt-resource >= 25 moved it
        from azure.mgmt.resource.subscriptions import SubscriptionClient  # noqa: PLC0415

    cred = DefaultAzureCredential()
    out: list[Device] = []
    for sub in SubscriptionClient(cred).subscriptions.list():
        cc = ComputeManagementClient(cred, sub.subscription_id)
        for vm in cc.virtual_machines.list_all():
            rg = vm.id.split("/resourceGroups/")[1].split("/")[0]
            state = "unknown"
            try:
                iv = cc.virtual_machines.instance_view(rg, vm.name)
                state = next((s.code for s in iv.statuses or []
                              if s.code and s.code.startswith("PowerState/")), state)
            except Exception:  # noqa: BLE001
                pass
            user_data = ""
            try:
                user_data = _b64(cc.virtual_machines.get(rg, vm.name, expand="userData").user_data)
            except Exception:  # noqa: BLE001
                pass
            ref = vm.storage_profile.image_reference if vm.storage_profile else None
            publisher = (ref.publisher if ref else "") or (vm.plan.publisher if vm.plan else "") or ""
            offer = (ref.offer if ref else "") or ""
            out.append(Device(
                source="azure", where=sub.display_name or sub.subscription_id, group=rg,
                name=vm.name, kind=f"{publisher} {offer}".strip(), state=state,
                ident=vm.vm_id or vm.id,
                is_fortinet="fortinet" in publisher.lower() or "forti" in offer.lower(),
                blob=_blob(vm.tags or {}, user_data, vm.name, vm.vm_id),
            ))
    return out


def collect_oci(profiles: list[str]) -> list[Device]:
    import oci  # noqa: PLC0415

    out: list[Device] = []
    for profile in profiles or ["DEFAULT"]:
        cfg = oci.config.from_file(profile_name=profile)
        tenancy = cfg["tenancy"]
        ident = oci.identity.IdentityClient(cfg)
        comps = [tenancy] + [c.id for c in oci.pagination.list_call_get_all_results(
            ident.list_compartments, tenancy, compartment_id_in_subtree=True,
            access_level="ANY", lifecycle_state="ACTIVE").data]
        regions = [r.region_name for r in ident.list_region_subscriptions(tenancy).data]
        for region in regions:
            compute = oci.core.ComputeClient({**cfg, "region": region})
            images: dict[str, str] = {}
            for comp in comps:
                for inst in oci.pagination.list_call_get_all_results(
                        compute.list_instances, comp).data:
                    if inst.lifecycle_state == "TERMINATED":
                        continue
                    img_id = getattr(inst.source_details, "image_id", None) or inst.image_id or ""
                    if img_id and img_id not in images:
                        try:
                            images[img_id] = compute.get_image(img_id).data.display_name or ""
                        except Exception:  # noqa: BLE001
                            images[img_id] = ""
                    meta = dict(inst.metadata or {})
                    meta["user_data"] = _b64(meta.get("user_data"))
                    image = images.get(img_id, "")
                    out.append(Device(
                        source="oci", where=region, group=comp.split(".")[-1][:12],
                        name=inst.display_name, kind=image, state=inst.lifecycle_state,
                        ident=inst.id, is_fortinet="forti" in image.lower(),
                        blob=_blob(inst.freeform_tags or {}, inst.defined_tags or {}, meta,
                                   inst.display_name, inst.id),
                    ))
    return out


# ── Asset Management (direct calls; PyPI's pyfortiassetmgmt is the older 1.x) ─
class AssetMgmt:
    def __init__(self, api_id: str, password: str, account_id: int | None, timeout: float = 30):
        self.account_id = account_id
        self.timeout = timeout
        r = requests.post(ASSET_AUTH, json={"username": api_id, "password": password,
                                            "client_id": "assetmanagement",
                                            "grant_type": "password"}, timeout=timeout)
        if r.status_code != 200 or not (r.json() or {}).get("access_token"):
            raise RuntimeError(f"Asset Management auth failed (HTTP {r.status_code})")
        self.token = r.json()["access_token"]

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if self.account_id is not None:
            body = {**body, "accountId": self.account_id}
        r = requests.post(f"{ASSET_API}/{path}", json=body, timeout=self.timeout,
                          headers={"Authorization": f"Bearer {self.token}"})
        data = r.json() if r.content else {}
        if r.status_code >= 400 or data.get("status", 0) != 0:
            raise RuntimeError(f"Asset Management {path}: {data.get('message') or r.status_code}")
        return data

    def products(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        expire = (date.today() + timedelta(days=365 * 100)).isoformat()
        page, pages = 1, 1
        while page <= pages:
            data = self.post("products/list", {"expireBefore": expire, "pageNumber": page})
            for a in data.get("assets") or []:
                if a.get("serialNumber"):
                    out[a["serialNumber"]] = a
            pages = int(data.get("totalPages") or 1)
            page += 1
        return out

    def product(self, serial: str) -> dict[str, Any] | None:
        assets = self.post("products/list", {"serialNumber": serial}).get("assets") or []
        return next((a for a in assets if a.get("serialNumber") == serial), None)

    def decommission(self, serials: list[str]) -> dict[str, Any]:
        return self.post("products/decommission", {"serialNumbers": serials})


# ── Classification ──────────────────────────────────────────────────────────
@dataclass
class Row:
    serial: str
    status: str
    token_status: str
    config: str
    product: str
    description: str
    verdict: str = ""
    reason: str = ""
    devices: list[str] = field(default_factory=list)
    points_window: float | None = None
    asset: str = ""
    asset_decommissioned: bool | None = None


@dataclass
class Scan:
    devices: list[Device]
    hosts_read: set[str]
    failed: dict[str, str]      # pod host or cloud name -> why it was not read


KEEP_FIELDS = ("serial", "pod", "fabric", "config", "description")


@dataclass
class Keep:
    """What must never be stopped or decommissioned."""

    rules: list[dict[str, str]]
    must_read: set[str]         # pods a real run has to read first

    def reason(self, serial: str, config_id: Any, config: str, desc: str,
               hits: list[Device]) -> str | None:
        """Why this license is kept, or None. Every field of a rule has to match."""
        m = OWNER_RX.match(desc.strip())
        fabrics = {d.group.lower() for d in hits if d.source == "fabric-studio"}
        pods = {d.where for d in hits if d.source == "fabric-studio"}
        if m:
            fabrics.add(m.group(1).lower())
            pods.add(_norm_host(m.group(3) or ""))
        for rule in self.rules:
            tests = {
                "serial": lambda v: v.upper() == serial.upper(),
                "pod": lambda v: _norm_host(v) in pods or bool(re.search(
                    rf"(?<![\w.-]){re.escape(_norm_host(v))}(?![\w-]|\.\w)", desc.lower())),
                "fabric": lambda v: v.lower() in fabrics,
                "config": lambda v: v in (str(config_id), config),
                "description": lambda v: v.lower() in desc.lower(),
            }
            if all(tests[k](rule[k]) for k in KEEP_FIELDS if k in rule):
                return rule["why"]
        return None


def load_keep(path: str) -> Keep:
    """Read the keep list. Anything unclear is an error: a typo must not quietly
    leave a license unprotected."""
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, dict) or set(data) - {"keep", "must_read"}:
        raise ValueError('expected {"keep": [...], "must_read": [...]}')
    rules = data.get("keep")
    if not isinstance(rules, list) or not rules:
        raise ValueError('"keep" is empty')
    for i, rule in enumerate(rules, 1):
        if not isinstance(rule, dict) or set(rule) - {"why", *KEEP_FIELDS}:
            raise ValueError(f"rule {i}: use only why, {', '.join(KEEP_FIELDS)}")
        if not all(isinstance(v, str) and v.strip() for v in rule.values()):
            raise ValueError(f"rule {i}: every value must be non-empty text")
        if "why" not in rule or len(rule) < 2:
            raise ValueError(f"rule {i}: needs a why and at least one of {', '.join(KEEP_FIELDS)}")
    must = data.get("must_read", [])
    if not isinstance(must, list) or not all(isinstance(h, str) and h.strip() for h in must):
        raise ValueError('"must_read" must be a list of pod names')
    return Keep(rules=rules, must_read={_norm_host(h) for h in must})


def _norm_host(h: str) -> str:
    return re.sub(r"^https?://", "", h or "").rstrip("/").split(":")[0].lower()


def _is_vm_product(product: str) -> bool:
    p = product.lower()
    return not product or "virtual machine" in p or "-vm" in p or p.endswith(" vm")


def _named_in(desc: str, d: Device) -> bool:
    words = set(re.split(r"[\s,;:()\[\]/]+", desc.lower()))
    return bool(d.ident and len(d.ident) >= 6 and d.ident.lower() in desc.lower()) or \
        (len(d.name) >= 5 and d.name.lower() in words)


def classify(ent: dict[str, Any], product: str, scan: Scan) -> tuple[str, str, list[Device]]:
    serial = str(ent.get("serialNumber") or "")
    status = str(ent.get("status") or "").upper()
    token = str(ent.get("token") or "")
    used = str(ent.get("tokenStatus") or "").upper() == "USED"
    desc = str(ent.get("description") or "").strip()

    if status != "ACTIVE":
        return status or "UNKNOWN", "not ACTIVE, so not billing", []

    hits = [d for d in scan.devices
            if (serial and serial in d.blob) or (len(token) >= 8 and token in d.blob)]
    m_api = FS_API_RX.match(desc)
    if not hits and m_api:
        hits = [d for d in scan.devices if m_api.group(1) in d.blob]
    m_owner = OWNER_RX.match(desc)
    if not hits and m_owner:
        # The fabric may have moved pods since the description was written, so
        # look for that fabric + node on every pod read, not only the named one.
        hits = [d for d in scan.devices if d.source == "fabric-studio"
                and d.group == m_owner.group(1) and d.name == m_owner.group(2)]
    if not hits and desc and not OWNER_RX.match(desc):
        hits = [d for d in scan.devices if _named_in(desc, d)]
    if hits:
        where = ", ".join(d.label for d in hits)
        if all(d.is_off for d in hits):
            return "DEVICE_OFF", f"only on stopped instance(s): {where}", hits
        return "IN_USE", f"held by {where}", hits

    if not _is_vm_product(product):
        return "REVIEW", f"{product} license, not a VM; check by hand", []
    # Anything not read may hold the license, so these come before every verdict
    # that --stop acts on. NOTUSED is no proof either: a token made again for a
    # licensed device also reads NOTUSED.
    pod = _norm_host(m_owner.group(3) or "") if m_owner else ""
    if pod and pod not in scan.hosts_read:
        return "REVIEW", f"owned by pod {pod}, which this run did not read", []
    if scan.failed:
        return "REVIEW", ("not found, but these were not read: "
                          + ", ".join(sorted(scan.failed))), []
    if m_api:
        # The uuid is the API user's, the same on every license Fabric Studio
        # makes, so it cannot show that the device is gone.
        return "REVIEW", ("made by Fabric Studio, which does not say for which device; read "
                          "the devices (--device-serials) or name it with --serial"), []
    if not used:
        return "NEVER_USED", "token never redeemed and nothing holds it", []

    if pod:
        return "ORPHANED", (f"no pod has node {m_owner.group(1)}/{m_owner.group(2)} "
                            f"(written for pod {pod})"), []
    return "UNCLAIMED", "redeemed, but no Fabric Studio device or cloud VM holds it", []


# ── Main ────────────────────────────────────────────────────────────────────
def build_rows(flex: FortiFlexClient, scan: Scan, points_days: int,
               account_id: int | None = None, keep: Keep | None = None) -> list[Row]:
    configs = {c.get("id", c.get("configId")): c for c in flex.configs()}
    rows: list[Row] = []
    points: dict[str, float] = {}
    for prog in flex.programs():
        sn = prog.get("serialNumber")
        if not sn:
            continue
        if points_days:
            end = date.today()
            try:
                for p in flex.points(sn, (end - timedelta(days=points_days)).isoformat(),
                                     end.isoformat(), account_id=account_id):
                    points[str(p.get("serialNumber"))] = float(p.get("points") or 0)
            except Exception as e:  # noqa: BLE001 -- points are a nice-to-have
                print(f"note: points for program {sn} unavailable ({e})", file=sys.stderr)
        for ent in flex.entitlements(program_serial=sn, account_id=account_id):
            cfg = configs.get(ent.get("configId")) or {}
            product = str((cfg.get("productType") or {}).get("name") or "")
            verdict, reason, hits = classify(ent, product, scan)
            serial = str(ent.get("serialNumber") or "")
            cfg_name = str(cfg.get("name") or cfg.get("configName") or ent.get("configId") or "")
            why = keep.reason(serial, ent.get("configId"), cfg_name,
                              str(ent.get("description") or ""), hits) if keep else None
            if why:
                verdict, reason = "KEEP", f"{why} (without the keep list: {verdict}, {reason})"
            rows.append(Row(
                serial=serial, status=str(ent.get("status") or ""),
                token_status=str(ent.get("tokenStatus") or ""),
                config=cfg_name,
                product=product, description=str(ent.get("description") or ""),
                verdict=verdict, reason=reason, devices=[d.label for d in hits],
                points_window=points.get(serial),
            ))
    return rows


SERIAL_RX = re.compile(
    r"(?:Serial[-_ ]?(?:Number|No\.?)|serialNumber|\"serial\")\s*[:=]\s*\"?([A-Z0-9][A-Z0-9-]{7,19})", re.I)


def parse_serial(text: str) -> str:
    """The serial in a device's own output: FortiOS-style ``get system status``
    (FGT, FMG, FAZ, FAC, FSM), ``Serial No: ...`` lines, or JSON. A bare serial
    passes through."""
    text = str(text or "").strip()
    m = SERIAL_RX.search(text)
    if m:
        return m.group(1).upper()
    return text.upper() if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{7,19}", text) else ""


def load_device_serials(path: str, scan: Scan) -> tuple[int, int]:
    """Merge serials read from the devices themselves into the scan.

    ``path`` is JSON: a list of {"pod", "fabric", "device", "serial"} where
    ``serial`` is the serial or the raw output it was read from. This is the
    strongest match there is: the device reports the license it runs on.
    Returns (matched to a known device, added as a new device)."""
    with open(path) as f:
        entries = json.load(f)
    matched = added = 0
    for e in entries:
        serial = parse_serial(e.get("serial", ""))
        if not serial:
            continue
        pod, fabric, name = _norm_host(str(e.get("pod", ""))), str(e.get("fabric", "")), str(e.get("device", ""))
        dev = next((d for d in scan.devices if d.source == "fabric-studio" and d.where == pod
                    and d.group == fabric and d.name == name), None)
        if dev:
            dev.blob += f" probed-serial:{serial}"
            matched += 1
        else:
            scan.devices.append(Device(
                source="fabric-studio", where=pod, group=fabric, name=name, kind="probed",
                state=str(e.get("state") or "running"), is_fortinet=True,
                blob=f"probed-serial:{serial}"))
            added += 1
    return matched, added


def unmatched_fortinet(scan: Scan, rows: list[Row]) -> list[Device]:
    """Running Fortinet VMs that matched no license: licensed by hand, by another
    account, or PAYG. Shown so nothing they need is stopped blindly."""
    held = {lbl for r in rows for lbl in r.devices}
    return [d for d in scan.devices if d.is_fortinet and not d.is_off and d.label not in held]


def print_table(rows: list[Row], points_days: int) -> None:
    order = {"NEVER_USED": 0, "ORPHANED": 1, "UNCLAIMED": 2, "DEVICE_OFF": 3, "REVIEW": 4,
             "IN_USE": 5, "KEEP": 6}
    rows = sorted(rows, key=lambda r: (order.get(r.verdict, 9), r.config, r.serial))
    pts_head = f"PTS/{points_days}d" if points_days else ""
    print(f"\n{'VERDICT':<11} {'SERIAL':<20} {'CONFIG':<26} {'TOKEN':<8} {pts_head:<9} "
          f"{'ASSET':<14} REASON")
    for r in rows:
        pts = "" if r.points_window is None else f"{r.points_window:g}"
        print(f"{r.verdict:<11} {r.serial:<20} {r.config[:26]:<26} {r.token_status[:8]:<8} "
              f"{pts:<9} {r.asset[:14]:<14} {r.reason}")
        if r.description:
            print(f"{'':<11} description: {r.description}")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))


CLOUDS: dict[str, Callable[[argparse.Namespace], list[Device]]] = {
    "aws": lambda a: collect_aws(a.aws_profile),
    "azure": lambda a: collect_azure(),
    "oci": lambda a: collect_oci(a.oci_profile),
}


def scan_everything(args: argparse.Namespace) -> Scan:
    scan = Scan(devices=[], hosts_read=set(), failed={})
    hosts = list(args.fs_host)
    if args.fs_hosts_file:
        with open(args.fs_hosts_file) as f:
            hosts += [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
    hosts += [h.strip() for h in os.environ.get("FABRICSTUDIO_HOSTS", "").split(",") if h.strip()]
    for h in dict.fromkeys(hosts):
        creds = fs_credentials(h)
        if not creds:
            scan.failed[_norm_host(h)] = "no Fabric Studio credentials"
            continue
        try:
            fs = FabricStudio(h, *creds)
            found = collect_devices(fs)
            fs.close()
            scan.devices += found
            scan.hosts_read.add(_norm_host(h))
            print(f"fabric-studio {h}: {len(found)} devices", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            scan.failed[_norm_host(h)] = str(e)[:120]
    if not hosts:
        print("warning: no Fabric Studio hosts given", file=sys.stderr)

    for name in [c.strip() for c in args.clouds.split(",") if c.strip()]:
        if name not in CLOUDS:
            scan.failed[name] = "unknown cloud name"
            continue
        try:
            found = CLOUDS[name](args)
            scan.devices += found
            print(f"{name}: {len(found)} instances", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 -- missing SDK, no creds, no access
            scan.failed[name] = f"{type(e).__name__}: {str(e)[:120]}"
    for src, why in scan.failed.items():
        print(f"warning: {src} not read ({why}); redeemed licenses that match nothing "
              "stay REVIEW. Drop it from --clouds if you don't use it.", file=sys.stderr)
    return scan


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fs-host", action="append", default=[], help="Fabric Studio pod (repeat)")
    ap.add_argument("--fs-hosts-file", help="file with one Fabric Studio host per line")
    ap.add_argument("--device-serials", metavar="FILE",
                    help="JSON list of {pod, fabric, device, serial} read from the devices themselves")
    ap.add_argument("--clouds", default="aws,azure,oci",
                    help="clouds to scan (comma list, '' for none). Default: aws,azure,oci")
    ap.add_argument("--aws-profile", action="append", default=[], help="AWS profile (repeat)")
    ap.add_argument("--oci-profile", action="append", default=[], help="OCI profile (repeat)")
    ap.add_argument("--account-id", type=int,
                    default=int(os.environ["FORTICLOUD_ACCOUNT_ID"])
                    if os.environ.get("FORTICLOUD_ACCOUNT_ID") else None)
    ap.add_argument("--points-days", type=int, default=7,
                    help="FortiFlex points used per serial over this many days (0 = skip)")
    ap.add_argument("--no-assets", action="store_true", help="skip Asset Management")
    ap.add_argument("--json", metavar="FILE", help="also write the listing as JSON")
    ap.add_argument("--stop", action="store_true",
                    help="stop NEVER_USED, ORPHANED and UNCLAIMED (or only --serial ones)")
    ap.add_argument("--include-device-off", action="store_true",
                    help="with --stop, also stop licenses held only by stopped instances")
    ap.add_argument("--decommission", action="store_true",
                    help="decommission Asset Management products of STOPPED entitlements acted on")
    ap.add_argument("--serial", action="append", default=[],
                    help="act only on these serials (repeat); the only way to act on REVIEW/IN_USE")
    ap.add_argument("--keep", metavar="FILE", default=os.environ.get("FLEX_KEEP_FILE"),
                    help="keep list (JSON): never stopped or decommissioned, not even with --serial. "
                         "Required by --stop and --decommission. Default: FLEX_KEEP_FILE")
    ap.add_argument("--yes", action="store_true", help="really do it (otherwise print the plan)")
    args = ap.parse_args(argv)

    keep: Keep | None = None
    if args.keep:
        try:
            keep = load_keep(args.keep)
        except (OSError, ValueError) as e:
            print(f"error: keep list {args.keep}: {e}", file=sys.stderr)
            return 2
    elif args.stop or args.decommission:
        print("error: --stop and --decommission need a keep list (--keep FILE or FLEX_KEEP_FILE)",
              file=sys.stderr)
        return 2

    flex = FortiFlexClient.from_env()
    scan = scan_everything(args)
    if args.device_serials:
        m, a = load_device_serials(args.device_serials, scan)
        print(f"device serials: {m} matched to Fabric Studio devices, {a} added", file=sys.stderr)
    rows = build_rows(flex, scan, args.points_days, args.account_id, keep)

    assets: AssetMgmt | None = None
    if not args.no_assets:
        try:
            assets = AssetMgmt(os.environ["FORTIFLEX_USER"], os.environ["FORTIFLEX_PASS"],
                               args.account_id)
            products = assets.products()
            for r in rows:
                a = products.get(r.serial)
                r.asset = str(a.get("productModel") or "registered") if a else "not listed"
                r.asset_decommissioned = bool(a.get("isDecommissioned")) if a else None
        except Exception as e:  # noqa: BLE001
            print(f"warning: Asset Management lookup failed: {e}", file=sys.stderr)
            assets = None

    print_table(rows, args.points_days)
    loose = unmatched_fortinet(scan, rows)
    if loose:
        print(f"\nRunning Fortinet VMs that matched no license ({len(loose)}). If one of these "
              "runs on one of YOUR FortiFlex licenses, that license shows as UNCLAIMED above:")
        for d in loose:
            print(f"  {d.label}  [{d.kind}] {d.state}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"licenses": [asdict(r) for r in rows],
                       "unmatched_fortinet_vms": [d.label for d in loose],
                       "not_read": scan.failed}, f, indent=2)
        print(f"\nwrote {args.json}")

    if not (args.stop or args.decommission):
        return 0

    by_serial = {r.serial: r for r in rows}
    unknown = [s for s in args.serial if s not in by_serial]
    if unknown:
        print(f"error: not in this account's FortiFlex list: {', '.join(unknown)}", file=sys.stderr)
        return 2

    kept = [s for s in args.serial if by_serial[s].verdict == "KEEP"]
    if kept:
        print(f"error: on the keep list, take them off it first: {', '.join(kept)}", file=sys.stderr)
        return 2

    to_stop: list[Row] = []
    if args.stop:
        if args.serial:
            to_stop = [by_serial[s] for s in args.serial if by_serial[s].status.upper() == "ACTIVE"]
        else:
            want = STOPPABLE | ({"DEVICE_OFF"} if args.include_device_off else set())
            to_stop = [r for r in rows if r.verdict in want]
    stop_serials = {r.serial for r in to_stop}
    decom: list[Row] = []
    if args.decommission:
        pool = [by_serial[s] for s in args.serial] if args.serial else rows
        decom = [r for r in pool if r.verdict != "KEEP"
                 and (r.status.upper() == "STOPPED" or r.serial in stop_serials)
                 and r.asset not in ("", "not listed") and not r.asset_decommissioned]

    print("\nPLAN")
    for r in to_stop:
        warn = "  <-- an instance holds this" if r.verdict == "IN_USE" else ""
        print(f"  stop          {r.serial}  ({r.verdict}: {r.reason}){warn}")
    for r in decom:
        print(f"  decommission  {r.serial}  (asset {r.asset})")
    if not to_stop and not decom:
        print("  nothing to do")
        return 0
    unread = sorted(keep.must_read - scan.hosts_read) if keep else []
    if unread:
        print(f"\nBLOCKED: these pods must be read first: {', '.join(unread)}")
        if args.yes:
            print("error: nothing was changed", file=sys.stderr)
            return 2
    if not args.yes:
        print("\nDry run: add --yes to do the above.")
        return 0

    failed = 0
    stopped_ok: set[str] = set()
    for r in to_stop:
        try:
            flex.stop_entitlement(r.serial)
            now = _find(flex, r.serial, args.account_id)
            print(f"stopped {r.serial}: status now {now.get('status', '?')}")
            if str(now.get("status", "")).upper() == "STOPPED":
                stopped_ok.add(r.serial)
            else:
                failed += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAILED to stop {r.serial}: {e}")
            failed += 1

    if decom and assets is None:
        print("error: Asset Management unavailable, so nothing was decommissioned", file=sys.stderr)
        return 1
    ready = [r.serial for r in decom if r.status.upper() == "STOPPED" or r.serial in stopped_ok]
    for r in decom:
        if r.serial not in ready:
            print(f"skipped decommission of {r.serial}: its entitlement did not reach STOPPED")
    if ready and assets is not None:
        try:
            assets.decommission(ready)
            for s in ready:
                a = assets.product(s)
                state = "gone from list" if a is None else (
                    "decommissioned" if a.get("isDecommissioned") else "STILL REGISTERED")
                print(f"decommission {s}: {state}")
                failed += state == "STILL REGISTERED"
        except Exception as e:  # noqa: BLE001
            print(f"FAILED to decommission {', '.join(ready)}: {e}")
            failed += 1
    return 1 if failed else 0


def _find(flex: FortiFlexClient, serial: str, account_id: int | None = None) -> dict[str, Any]:
    """Read one entitlement back after a change (the list call has no serial filter)."""
    for prog in flex.programs():
        for e in flex.entitlements(program_serial=prog.get("serialNumber"), account_id=account_id):
            if e.get("serialNumber") == serial:
                return dict(e)
    return {}


if __name__ == "__main__":
    sys.exit(main())
