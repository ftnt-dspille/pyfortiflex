"""In-memory FortiFlex for the offline tests.

A real FortiFlexClient whose HTTP layer (``post``) is replaced, so the client's own
payload building, envelope unwrapping and name resolution all run. Every call is
recorded in ``calls``.
"""

from __future__ import annotations

from typing import Any

from pyfortiflex import FlexError, FortiFlexClient


class FakeFortiFlex(FortiFlexClient):
    def __init__(
        self,
        *,
        programs: list[dict[str, Any]] | None = None,
        configs: list[dict[str, Any]] | None = None,
        entitlements: list[dict[str, Any]] | None = None,
        failing_serials: set[str] | None = None,
        create_returns_token: bool = True,
    ) -> None:
        super().__init__("id", "pw")
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.programs_ = (
            programs if programs is not None else [{"serialNumber": "P1", "accountId": 9}]
        )
        self.configs_: list[dict[str, Any]] = [dict(c) for c in configs or []]
        self.ents: dict[str, dict[str, Any]] = {
            str(e["serialNumber"]): dict(e) for e in entitlements or []
        }
        self.failing = failing_serials or set()
        self.create_returns_token = create_returns_token
        self._next_serial = 1000
        self._next_config = 500

    def paths(self, path: str) -> list[dict[str, Any]]:
        """The payloads sent to ``path``, in order."""
        return [body for name, body in self.calls if name == path]

    def post(self, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = dict(payload or {})
        self.calls.append((path, body))
        if path == "programs/list":
            return {"status": 0, "programs": list(self.programs_)}
        if path == "configs/list":
            return {"status": 0, "configs": [dict(c) for c in self.configs_]}
        if path == "configs/create":
            self._next_config += 1
            cfg = {
                "id": self._next_config,
                "name": body["name"],
                "productType": {"id": body["productTypeId"]},
                "parameters": body.get("parameters", []),
                "status": "ACTIVE",
            }
            self.configs_.append(cfg)
            return {"status": 0, "configs": cfg}
        if path == "configs/update":
            cfg = next(c for c in self.configs_ if c["id"] == body["id"])
            if body.get("name"):
                cfg["name"] = body["name"]
            if body.get("parameters") is not None:
                cfg["parameters"] = body["parameters"]
            return {"status": 0, "configs": dict(cfg)}
        if path == "entitlements/list":
            wanted = body.get("configId")
            ents = [
                dict(e) for e in self.ents.values() if wanted is None or e.get("configId") == wanted
            ]
            return {"status": 0, "entitlements": ents}
        if path == "entitlements/vm/create":
            out: list[dict[str, Any]] = []
            for _ in range(int(body.get("count", 1))):
                self._next_serial += 1
                serial = f"FGVMTEST{self._next_serial}"
                ent: dict[str, Any] = {
                    "serialNumber": serial,
                    "configId": body["configId"],
                    "description": body.get("description", ""),
                    "status": "PENDING",
                    "tokenStatus": "NOTUSED",
                }
                self.ents[serial] = ent
                out.append({**ent, "token": f"NEW-{serial}"} if self.create_returns_token else ent)
            return {"status": 0, "entitlements": out}

        serial = str(body.get("serialNumber", ""))
        if serial and serial in self.failing:
            raise FlexError(f"FortiFlex {path} returned status -2: no such serial {serial}")
        if serial and serial not in self.ents and path.startswith("entitlements/"):
            raise FlexError(f"FortiFlex {path} returned status -2: no such serial {serial}")
        if path == "entitlements/vm/token":
            return {
                "status": 0,
                "entitlements": [{"serialNumber": serial, "token": f"TOK-{serial}"}],
            }
        if path in ("entitlements/stop", "entitlements/reactivate"):
            self.ents[serial]["status"] = "STOPPED" if path.endswith("stop") else "ACTIVE"
            return {"status": 0, "entitlements": [dict(self.ents[serial])]}
        raise AssertionError(f"unexpected FortiFlex call {path} {body}")
