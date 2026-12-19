"""Offline tests: fake FortiFlex, Fabric Studio, clouds and Asset Management. No network."""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import flex_cleanup as fc  # noqa: E402

POD = "pod-a.example.net"


def ent(serial, status="ACTIVE", token_status="USED", desc="", token="", cfg=1):
    return {"serialNumber": serial, "status": status, "tokenStatus": token_status,
            "description": desc, "token": token, "configId": cfg}


ENTS = [
    ent("FSRVM-INUSE", desc="fabric demo node soar pod pod-a.example.net"),
    ent("FGVM-NEVER", token_status="NOTUSED", token="TOKNEVER1"),
    ent("FGVM-ORPH", desc="fabric gone node fgt pod pod-a.example.net"),
    ent("FGVM-FSAPI", desc="API:abc-123"),
    ent("FGVM-OFF", token="TOKOFF123"),
    ent("FGVM-EC2", token="TOKEC2XYZ"),
    ent("FGVM-AZNAME", desc="cust-hub-fgt1"),
    ent("FGVM-LOOSE", desc="customer cloud lab"),
    ent("FGVM-ELSEPOD", desc="fabric x node y pod pod-b.example.net"),
    ent("FEDR-SVC", cfg=2),
    ent("FGVM-STOPPED", status="STOPPED"),
]


class FakeFlex:
    def __init__(self, ents):
        self.ents = {e["serialNumber"]: dict(e) for e in ents}
        self.stopped: list[str] = []
        self.account_ids: list = []

    def programs(self):
        return [{"serialNumber": "ELAVM1"}]

    def configs(self, program_serial=None):
        return [{"id": 1, "name": "FGT lab", "productType": {"name": "FortiGate-VM"}},
                {"id": 2, "name": "EDR", "productType": {"name": "FortiEDR"}}]

    def entitlements(self, program_serial=None, config_id=None, account_id=None, **_):
        self.account_ids.append(account_id)
        return [dict(e) for e in self.ents.values()]

    def points(self, sn, start, end, account_id=None):
        return [{"serialNumber": "FGVM-NEVER", "points": 4.5}]

    def stop_entitlement(self, serial):
        self.stopped.append(serial)
        self.ents[serial]["status"] = "STOPPED"
        return [self.ents[serial]]


def D(source, name, state="running", blob="", **kw):
    return fc.Device(source, kw.pop("where", POD if source == "fabric-studio" else "x"),
                     kw.pop("group", "g"), name, kw.pop("kind", ""), state, blob=blob, **kw)


DEVICES = [
    D("fabric-studio", "soar", blob="serial FSRVM-INUSE"),
    D("fabric-studio", "fgt-off", state="stopped", blob="TOKOFF123"),
    D("aws", "lab-fgt", blob="config system\n LICENSE-TOKEN:TOKEC2XYZ", ident="i-0abc12345"),
    D("azure", "cust-hub-fgt1", state="PowerState/running", ident="vm-guid-1"),
]


def rows(devices=DEVICES, read=frozenset({POD}), failed=None):
    scan = fc.Scan(devices=list(devices), hosts_read=set(read), failed=dict(failed or {}))
    return {r.serial: r for r in fc.build_rows(FakeFlex(ENTS), scan, points_days=7)}


def test_verdicts():
    v = rows()
    assert v["FSRVM-INUSE"].verdict == "IN_USE"
    assert v["FGVM-NEVER"].verdict == "NEVER_USED"
    assert v["FGVM-NEVER"].points_window == 4.5
    assert v["FGVM-ORPH"].verdict == "ORPHANED"
    assert v["FGVM-FSAPI"].verdict == "ORPHANED"
    assert v["FGVM-OFF"].verdict == "DEVICE_OFF"
    assert v["FGVM-EC2"].verdict == "IN_USE" and "aws:" in v["FGVM-EC2"].reason
    assert v["FGVM-AZNAME"].verdict == "IN_USE"          # description names the Azure VM
    assert v["FGVM-LOOSE"].verdict == "UNCLAIMED"
    assert v["FGVM-ELSEPOD"].verdict == "REVIEW"
    assert v["FEDR-SVC"].verdict == "REVIEW"              # not a VM license
    assert v["FGVM-STOPPED"].verdict == "STOPPED"


def test_anything_not_read_keeps_redeemed_licenses_in_review():
    v = rows(failed={"oci": "no config"})
    assert v["FGVM-LOOSE"].verdict == "REVIEW" and "oci" in v["FGVM-LOOSE"].reason
    assert v["FGVM-FSAPI"].verdict == "REVIEW"
    assert v["FGVM-NEVER"].verdict == "NEVER_USED"      # never redeemed: safe either way


def test_fs_uuid_match_counts_as_in_use():
    v = rows(devices=DEVICES + [D("fabric-studio", "n", blob="uuid abc-123")])
    assert v["FGVM-FSAPI"].verdict == "IN_USE"


def test_azure_deallocated_is_off():
    assert D("azure", "a", state="PowerState/deallocated").is_off
    assert not D("azure", "a", state="PowerState/running").is_off


def test_b64_user_data_decoded():
    assert "TOK" in fc._b64(base64.b64encode(b"LICENSE-TOKEN:TOK").decode())
    assert fc._b64("plain text") == "plain text"


def test_unmatched_fortinet_vms_listed():
    extra = D("aws", "fgt-payg", is_fortinet=True)
    scan = fc.Scan([*DEVICES, extra], {POD}, {})
    rs = fc.build_rows(FakeFlex(ENTS), scan, 0)
    assert [d.name for d in fc.unmatched_fortinet(scan, rs)] == ["fgt-payg"]


class FakeAssets:
    def __init__(self, *a, **k):
        self.decom: list[str] = []
        self.prods = {s: {"serialNumber": s, "productModel": "FortiGate-VM",
                          "isDecommissioned": False}
                      for s in ["FGVM-NEVER", "FGVM-ORPH", "FGVM-LOOSE", "FGVM-STOPPED",
                                "FSRVM-INUSE"]}

    def products(self):
        return self.prods

    def product(self, s):
        return self.prods.get(s)

    def decommission(self, serials):
        self.decom += serials
        for s in serials:
            self.prods[s]["isDecommissioned"] = True
        return {}


@pytest.fixture
def wired(monkeypatch):
    flex = FakeFlex(ENTS)
    assets = FakeAssets()
    monkeypatch.setenv("FORTIFLEX_USER", "u")
    monkeypatch.setenv("FORTIFLEX_PASS", "p")
    monkeypatch.delenv("FABRICSTUDIO_HOSTS", raising=False)
    monkeypatch.setattr(fc.FortiFlexClient, "from_env", classmethod(lambda cls: flex))
    monkeypatch.setattr(fc, "AssetMgmt", lambda *a, **k: assets)
    monkeypatch.setattr(fc, "fs_credentials", lambda h: ("admin", "pw"))
    monkeypatch.setattr(fc, "FabricStudio", lambda host, *a: SimpleNamespace(
        host=host, close=lambda: None))
    fs_devs = [d for d in DEVICES if d.source == "fabric-studio"]
    monkeypatch.setattr(fc, "collect_devices", lambda fs: list(fs_devs))
    monkeypatch.setattr(fc, "CLOUDS", {
        "aws": lambda a: [d for d in DEVICES if d.source == "aws"],
        "azure": lambda a: [d for d in DEVICES if d.source == "azure"],
        "oci": lambda a: [],
    })
    return flex, assets


def test_listing_changes_nothing(wired, capsys):
    flex, assets = wired
    assert fc.main(["--fs-host", POD]) == 0
    out = capsys.readouterr().out
    assert "UNCLAIMED" in out and "FGVM-LOOSE" in out
    assert flex.stopped == [] and assets.decom == []


def test_stop_without_yes_is_a_dry_run(wired, capsys):
    flex, assets = wired
    assert fc.main(["--fs-host", POD, "--stop", "--decommission"]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert flex.stopped == [] and assets.decom == []


def test_stop_and_decommission(wired):
    flex, assets = wired
    assert fc.main(["--fs-host", POD, "--stop", "--decommission", "--yes"]) == 0
    assert sorted(flex.stopped) == ["FGVM-FSAPI", "FGVM-LOOSE", "FGVM-NEVER", "FGVM-ORPH"]
    assert sorted(assets.decom) == ["FGVM-LOOSE", "FGVM-NEVER", "FGVM-ORPH", "FGVM-STOPPED"]


def test_failed_cloud_blocks_unclaimed_stops(wired, monkeypatch):
    flex, _ = wired
    def boom(a):
        raise RuntimeError("no creds")
    monkeypatch.setitem(fc.CLOUDS, "oci", boom)
    fc.main(["--fs-host", POD, "--stop", "--yes"])
    assert sorted(flex.stopped) == ["FGVM-NEVER", "FGVM-ORPH"]


def test_serial_limits_the_action(wired):
    flex, assets = wired
    assert fc.main(["--fs-host", POD, "--stop", "--decommission", "--serial", "FEDR-SVC",
                    "--yes"]) == 0
    assert flex.stopped == ["FEDR-SVC"]
    assert assets.decom == []  # no asset row for it in the fake


def test_device_off_needs_flag(wired):
    flex, _ = wired
    fc.main(["--fs-host", POD, "--stop", "--yes"])
    assert "FGVM-OFF" not in flex.stopped
    flex.stopped.clear()
    fc.main(["--fs-host", POD, "--stop", "--include-device-off", "--yes"])
    assert "FGVM-OFF" in flex.stopped


def test_unknown_serial_rejected(wired):
    assert fc.main(["--fs-host", POD, "--stop", "--serial", "NOPE", "--yes"]) == 2


def test_collect_devices_merges_runtime_and_model():
    class FS:
        host = POD

        def objects(self, path):
            return {
                "api/v1/runtime/fabric": [{"id": 7, "name": "demo"}],
                "api/v1/model/fabric": [{"id": 7, "name": "demo"}],
                "api/v1/runtime/device": [{"fabric": 7, "name": "soar", "vm_type": "SOAR",
                                           "status": "running"}],
                "api/v1/model/device": [{"fabric": 7, "name": "soar",
                                         "parameters": {"license": {"serial": "FSRVM1"}}},
                                        {"fabric": 7, "name": "fgt"}],
            }[path]

    devs = {d.name: d for d in fc.collect_devices(FS())}
    assert devs["soar"].state == "running" and "FSRVM1" in devs["soar"].blob
    assert devs["soar"].group == "demo" and devs["soar"].is_fortinet
    assert devs["fgt"].state == "not installed" and devs["fgt"].is_off


def test_collect_aws_reads_tags_user_data_and_image(monkeypatch):
    ud = base64.b64encode(b"LICENSE-TOKEN:TOKEC2XYZ").decode()

    class EC2:
        def describe_regions(self):
            return {"Regions": [{"RegionName": "us-east-2"}]}

        def get_paginator(self, _):
            return SimpleNamespace(paginate=lambda: [{"Reservations": [{"Instances": [
                {"InstanceId": "i-1", "ImageId": "ami-f", "State": {"Name": "running"},
                 "Tags": [{"Key": "Name", "Value": "lab-fgt"}], "VpcId": "vpc-1"},
                {"InstanceId": "i-2", "ImageId": "ami-x", "State": {"Name": "terminated"}},
            ]}]}])

        def describe_images(self, ImageIds):
            if ImageIds == ["ami-x"]:
                raise RuntimeError("deregistered")
            return {"Images": [{"Name": "FortiGate-VM64-AWSONDEMAND build1234"}]}

        def describe_instance_attribute(self, InstanceId, Attribute):
            return {"UserData": {"Value": ud}}

    class Session:
        def __init__(self, profile_name=None):
            pass

        def client(self, name, region_name=None):
            return SimpleNamespace(get_caller_identity=lambda: {"Account": "123"}) \
                if name == "sts" else EC2()

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=Session))
    devs = fc.collect_aws([])
    assert len(devs) == 1
    d = devs[0]
    assert d.name == "lab-fgt" and d.is_fortinet and "TOKEC2XYZ" in d.blob
    assert d.where == "123/us-east-2"


def test_owner_description_matches_fabric_on_another_pod():
    moved = D("fabric-studio", "fgt", where="pod-c.example.net", group="gone")
    v = rows(devices=DEVICES + [moved])
    assert v["FGVM-ORPH"].verdict == "IN_USE"
    never = fc.classify(ent("X", token_status="NOTUSED", desc="fabric gone node fgt pod p"),
                        "FortiGate-VM", fc.Scan([moved], set(), {}))
    assert never[0] == "IN_USE"


def test_account_id_reaches_fortiflex(wired):
    flex, _ = wired
    fc.main(["--fs-host", POD, "--account-id", "42"])
    assert flex.account_ids and set(flex.account_ids) == {42}


def test_parse_serial_from_device_output():
    assert fc.parse_serial("Version: FortiGate-VM64 v7.6.1\nSerial-Number: FGVMMLTM26099999\n") == "FGVMMLTM26099999"
    assert fc.parse_serial("Serial Number: FMVMMLTM26001111") == "FMVMMLTM26001111"
    assert fc.parse_serial('{"serial": "FSRVMOTM26000777"}') == "FSRVMOTM26000777"
    assert fc.parse_serial("fsrvmotm26000777") == "FSRVMOTM26000777"
    assert fc.parse_serial("no serial here, sorry") == ""


def test_device_serials_turn_unclaimed_into_in_use(tmp_path):
    import json as _json
    f = tmp_path / "serials.json"
    f.write_text(_json.dumps([
        {"pod": POD, "fabric": "g", "device": "soar", "serial": "Serial-Number: FGVM-LOOSE"},
        {"pod": "pod-z.example.net", "fabric": "f", "device": "new", "serial": "FGVMNEVER99"},
    ]))
    scan = fc.Scan(devices=[D("fabric-studio", "soar", blob="serial FSRVM-INUSE")],
                   hosts_read={POD}, failed={})
    assert fc.load_device_serials(str(f), scan) == (1, 1)
    v = {r.serial: r for r in fc.build_rows(FakeFlex(ENTS), scan, 0)}
    assert v["FGVM-LOOSE"].verdict == "IN_USE"
    assert len(scan.devices) == 2 and scan.devices[1].is_fortinet
