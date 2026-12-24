"""Seed a running CRM with demo data for every lifecycle case, through the public API.

Every request is also a check: the script states the status it expects and prints PASS or FAIL,
so a run doubles as an end-to-end test of the deployed CRM, ACM and Auth.

    python scripts/seed_demo.py --base https://HOST/backend/lets --accounts accounts.json \
        [--insecure] [--grant-roles] [--only-checks]

``accounts.json`` (keep it out of git)::

    {"sales":   {"email": "...", "password": "...", "role_id": "..."},
     "field":   {...}, "ops": {...}, "hr": {...}, "manager": {...},
     "admin":   {"email": "...", "password": "..."}}

``--grant-roles`` first gives each test role its CRM permissions (see ROLE_PERMISSIONS) using the
admin account. ``--only-checks`` skips the bulk data and runs only the rule checks.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta

import httpx

# --- what each test role may do in CRM ---------------------------------------------------

_SALES = [
    "crm.customer.list",
    "crm.customer.read",
    "crm.customer.create",
    "crm.customer.update",
    "crm.inquiry.create",
    "crm.inquiry.list",
    "crm.inquiry.read",
    "crm.inquiry.update",
    "crm.inquiry.transition",
    "crm.activity.create",
    "crm.activity.void",
    "crm.quotation.manage",
    "crm.quotation.read",
    "crm.quotation.customer_decision",
    "crm.report.read",
]
ROLE_PERMISSIONS: dict[str, list[str]] = {
    "sales": _SALES,
    "field": [
        "crm.customer.list",
        "crm.customer.read",
        "crm.inquiry.list",
        "crm.inquiry.read",
        "crm.activity.create",
        "crm.report.read",
    ],
    "ops": [*_SALES, "crm.inquiry.list.all", "crm.report.read.all"],
    "hr": [
        "crm.customer.list",
        "crm.customer.read",
        "crm.inquiry.list",
        "crm.inquiry.list.all",
        "crm.inquiry.read",
        "crm.report.read",
        "crm.report.read.all",
    ],
    "manager": [
        *_SALES,
        "crm.inquiry.list.all",
        "crm.inquiry.manage.all",
        "crm.inquiry.review",
        "crm.inquiry.reopen",
        "crm.report.read.all",
    ],
}

_COMPLAINT_WORK = [
    "crm.complaint.create",
    "crm.complaint.read",
    "crm.complaint.list",
    "crm.complaint.handle",
    "crm.complaint.report",
]
_COMPLAINT_ALL = [
    *_COMPLAINT_WORK,
    "crm.complaint.list.all",
    "crm.complaint.manage.all",
    "crm.complaint.assign",
    "crm.complaint.reopen",
    "crm.complaint.category.manage",
    "crm.complaint.settings.manage",
    "crm.complaint.report.all",
]
ROLE_PERMISSIONS["sales"] = [*ROLE_PERMISSIONS["sales"], *_COMPLAINT_WORK]
ROLE_PERMISSIONS["ops"] = [*ROLE_PERMISSIONS["ops"], *_COMPLAINT_WORK]
ROLE_PERMISSIONS["field"] = [
    *ROLE_PERMISSIONS["field"],
    "crm.complaint.create",
    "crm.complaint.read",
    "crm.complaint.list",
]
ROLE_PERMISSIONS["hr"] = [
    *ROLE_PERMISSIONS["hr"],
    "crm.complaint.read",
    "crm.complaint.list.all",
    "crm.complaint.report.all",
]
ROLE_PERMISSIONS["manager"] = [*ROLE_PERMISSIONS["manager"], *_COMPLAINT_ALL]

ALL_CRM = sorted({p for names in ROLE_PERMISSIONS.values() for p in names} | {"crm.master.manage"})
ROLE_PERMISSIONS["admin"] = ALL_CRM
VERIFY = True

# --- tiny client -------------------------------------------------------------------------


class Checks:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def record(self, name: str, ok: bool, detail: str = "") -> bool:
        if ok:
            self.passed += 1
            print(f"  PASS  {name}")
        else:
            self.failed.append(name)
            print(f"  FAIL  {name}  {detail}")
        return ok


CHECKS = Checks()


class User:
    def __init__(self, base: str, name: str, account: dict, verify: bool) -> None:
        self.name = name
        self.base = base
        self.id = account.get("user_id")
        self.http = httpx.Client(verify=verify, timeout=60)
        login = self.http.post(
            f"{base}/auth/auth/login",
            json={"email": account["email"], "password": account["password"]},
        )
        if login.status_code != 200:
            sys.exit(f"login failed for {name}: {login.status_code} {login.text[:200]}")
        self.http.headers["Authorization"] = f"Bearer {login.json()['access_token']}"

    def call(
        self, method: str, path: str, expect: int | tuple[int, ...], label: str, **kwargs
    ) -> httpx.Response:
        url = path if path.startswith("http") else f"{self.base}/crm{path}"
        response = self.http.request(method, url, **kwargs)
        wanted = expect if isinstance(expect, tuple) else (expect,)
        CHECKS.record(
            f"[{self.name}] {label}",
            response.status_code in wanted,
            f"-> {response.status_code} (wanted {wanted}) {response.text[:300]}",
        )
        return response

    def get(self, path, label, expect=200, **kw):
        return self.call("GET", path, expect, label, **kw)

    def post(self, path, label, expect=201, **kw):
        return self.call("POST", path, expect, label, **kw)

    def patch(self, path, label, expect=200, **kw):
        return self.call("PATCH", path, expect, label, **kw)


def ts(days: float = 0) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


# --- seed data ---------------------------------------------------------------------------

CUSTOMERS = [
    {
        "name": "Shree Ganesh Steel Works",
        "city": "Ahmedabad",
        "state": "Gujarat",
        "contact_person": "Ramesh Patel",
        "phone": "+91 98250 11111",
        "email": "ramesh@ganeshsteel.example",
        "customer_type": "MANUFACTURER",
    },
    {
        "name": "Sunrise Developers",
        "city": "Pune",
        "state": "Maharashtra",
        "contact_person": "Anita Kulkarni",
        "phone": "+91 98220 22222",
        "customer_type": "BUILDER",
    },
    {
        "name": "Coastal Agro Foods",
        "city": "Kochi",
        "state": "Kerala",
        "contact_person": "Joseph Mathew",
        "email": "joseph@coastalagro.example",
    },
    {
        "name": "Metro Hospital Trust",
        "city": "Bengaluru",
        "state": "Karnataka",
        "contact_person": "Dr. Kavya Rao",
        "phone": "+91 99000 33333",
        "customer_type": "HOSPITAL",
    },
    {
        "name": "Vardhman Textiles",
        "city": "Surat",
        "state": "Gujarat",
        "area": "Udhna GIDC",
        "site_address": "Plot 42, Udhna GIDC, Surat 394210",
        "customer_type": "MANUFACTURER",
    },
    {
        "name": "Himalaya Cold Storage",
        "city": "Dehradun",
        "state": "Uttarakhand",
        "phone": "+91 94120 44444",
    },
    {
        "name": "Green Valley School",
        "city": "Jaipur",
        "state": "Rajasthan",
        "contact_person": "Principal Meena Sharma",
        "customer_type": "INSTITUTION",
    },
    {
        "name": "Royal Residency Hotel",
        "city": "Udaipur",
        "state": "Rajasthan",
        "email": "gm@royalresidency.example",
        "customer_type": "HOSPITALITY",
    },
    {
        "name": "Narmada Chemicals",
        "city": "Bharuch",
        "state": "Gujarat",
        "area": "Ankleshwar",
        "phone": "+91 98790 55555",
        "remark": "Large plant, safety audit every March",
    },
    {
        "name": "Deccan Logistics Park",
        "city": "Hyderabad",
        "state": "Telangana",
        "contact_person": "Srinivas Reddy",
        "customer_type": "WAREHOUSE",
    },
    {"name": "Blue Ocean Exports", "city": "Chennai", "state": "Tamil Nadu", "country": "India"},
    {
        "name": "Kalpana Residential Society",
        "city": "Nashik",
        "state": "Maharashtra",
        "contact_person": "Secretary Vijay Joshi",
        "customer_type": "RESIDENTIAL",
    },
    {"name": "Tata Nagar Workshop", "city": "Jamshedpur", "state": "Jharkhand"},
    {
        "name": "Lotus Mall",
        "city": "Lucknow",
        "state": "Uttar Pradesh",
        "email": "facility@lotusmall.example",
        "customer_type": "COMMERCIAL",
    },
    {
        "name": "Sai Krupa Dairy",
        "city": "Anand",
        "state": "Gujarat",
        "contact_person": "Mahesh Desai",
        "phone": "+91 97250 66666",
    },
    {"name": "Old Lead Without Contact", "city": "Indore", "state": "Madhya Pradesh"},
]


class Seeder:
    def __init__(self, users: dict[str, User], tag: str) -> None:
        self.u = users
        self.tag = tag
        masters = users["sales"].get("/masters", "masters overview (all groups + products)")
        body = masters.json()
        self.codes: dict[str, list[str]] = {
            group: [v["code"] for v in values] for group, values in body["groups"].items()
        }
        self.products = body["products"]
        self.cycle = {g: itertools.cycle(c) for g, c in self.codes.items() if c}
        self.customer_ids: list[str] = []

    def next_code(self, group: str) -> str:
        return next(self.cycle[group])

    # --- building blocks --------------------------------------------------------------

    def customer(self, who: str, data: dict) -> dict:
        body = {**data, "remark": f"{data.get('remark', '')} [seed {self.tag}]".strip()}
        return self.u[who].post("/customers", f"create customer {data['name']}", json=body).json()

    def inquiry(self, who: str, label: str, *, customer_id=None, customer=None, **fields) -> dict:
        body = {
            "source_code": self.next_code("SOURCE"),
            "application_type_code": self.next_code("APPLICATION_TYPE"),
            "requirement": fields.pop("requirement", None),
            **fields,
        }
        if customer_id:
            body["customer_id"] = customer_id
        else:
            body["customer"] = customer
        return self.u[who].post("/inquiries", f"create inquiry: {label}", json=body).json()

    def activity(
        self,
        who: str,
        iid: str,
        channel: str,
        *,
        status="COMPLETED",
        expect=201,
        label=None,
        **codes,
    ) -> dict:
        body = {
            "channel": channel,
            "execution_status": status,
            "type_code": codes.pop("type_code", self.next_code("TYPE")),
            "location_code": codes.pop("location_code", self.next_code("LOCATION")),
            "category_code": codes.pop("category_code", self.next_code("CATEGORY")),
            "activity_code": codes.pop("activity_code", self.next_code("ACTIVITY")),
            "response_code": codes.pop("response_code", "WARM"),
            "remark": codes.pop("remark", f"{channel.lower()} with customer"),
            "occurred_at": codes.pop("occurred_at", ts(-1)),
            **codes,
        }
        return (
            self.u[who]
            .post(
                f"/inquiries/{iid}/activities",
                label or f"log {status} {channel}",
                expect,
                json=body,
            )
            .json()
        )

    def calls(self, who: str, iid: str, count: int) -> None:
        responses = ["COLD", "WARM", "HOT", "NOT RESPONCED", "WARM", "HOT", "WARM"]
        for i in range(count):
            self.activity(
                who,
                iid,
                "CALL",
                response_code=responses[i % len(responses)],
                remark=f"call {i + 1}: discussed requirement",
                occurred_at=ts(-(count - i)),
                label=f"call {i + 1}/{count}",
            )

    def version(self, who: str, iid: str) -> int:
        return self.u[who].get(f"/inquiries/{iid}", "read inquiry").json()["version"]

    def move(
        self, who: str, iid: str, stage: str, evidence: dict | None = None, expect=200, label=None
    ) -> httpx.Response:
        return self.u[who].post(
            f"/inquiries/{iid}/transitions",
            label or f"move to {stage}",
            expect,
            json={
                "target_stage": stage,
                "expected_version": self.version(who, iid),
                "evidence": evidence or {},
            },
        )

    def close(
        self, who: str, iid: str, outcome: str, evidence: dict, expect=202, label=None
    ) -> dict:
        return (
            self.u[who]
            .post(
                f"/inquiries/{iid}/transitions",
                label or f"request outcome {outcome}",
                expect,
                json={
                    "target_outcome": outcome,
                    "expected_version": self.version(who, iid),
                    "evidence": evidence,
                    "reason": "seed scenario",
                },
            )
            .json()
        )

    def decide(self, who: str, request_id: str, decision: str, expect=200, label=None) -> dict:
        return (
            self.u[who]
            .post(
                f"/transitions/{request_id}/decision",
                label or f"{decision} request",
                expect,
                json={"decision": decision, "reason": f"{decision}d by {who} in seed"},
            )
            .json()
        )

    def quotation(self, who: str, iid: str, lines: list[dict], send=True) -> dict:
        normalized = [
            {
                **line,
                "base_unit_price": line.get("base_unit_price", line.get("unit_price", "1000")),
                "agreed_unit_price": line.get("agreed_unit_price", line.get("unit_price", "1000")),
            }
            for line in lines
        ]
        q = (
            self.u[who]
            .post(f"/inquiries/{iid}/quotations", "create quotation draft", json={"lines": normalized})
            .json()
        )
        rev_id = q["revision_id"]
        if send:
            sub = self.u[who].post(
                f"/revisions/{rev_id}/submit",
                "submit quotation (auto-approve & finalize)",
                200,
                json={"expected_version": q["row_version"]},
            )
            self.u[who].post(
                f"/revisions/{rev_id}/send",
                "send finalized quotation via email",
                202,
                json={"channels": ["EMAIL"]},
            )
            return {"id": rev_id, "document_id": q["document_id"], **sub.json()}
        return {"id": rev_id, "document_id": q["document_id"], **q}

    def product_lines(self, n=1) -> list[dict]:
        lines = []
        for i, product in enumerate(self.products[:n]):
            unit = product["allowed_units"][i % len(product["allowed_units"])]
            lines.append({"product_id": product["id"], "quantity": str(2 + i), "unit_code": unit})
        return lines

    # --- walking the lifecycle --------------------------------------------------------

    PATH = ["UFA", "I&M", "FFI", "OFR", "UNG", "FFO"]

    def walk(self, who: str, iid: str, target: str, *, via_ung=True, products=1) -> str | None:
        """Walk an inquiry from UCC to ``target``. Returns the sent quotation id, if any."""
        quotation_id = None
        if target == "UCC":
            return None
        self.calls(who, iid, 7)
        self.activity(who, iid, "EMAIL", followup_action_code="EMAIL", remark="sent brochure")
        self.move(who, iid, "UFA")
        if target == "UFA":
            return None
        self.move(who, iid, "I&M", {"appointment_at": ts(2), "contact_confirmed": True})
        if target == "I&M":
            return None
        self.activity(who, iid, "VISIT", remark="site visit done")
        self.move(
            who,
            iid,
            "FFI",
            {
                "meeting_completed": True,
                "requirement": "Covered area with heavy-duty units",
                "next_action": "prepare offer",
            },
        )
        if target == "FFI":
            return None
        lines = self.product_lines(products)
        self.u[who].patch(
            f"/inquiries/{iid}",
            "add product lines",
            json={"expected_version": self.version(who, iid), "products": lines},
        )
        priced = [{**line, "unit_price": str(12500 + 2500 * i)} for i, line in enumerate(lines)]
        quotation_id = self.quotation(who, iid, priced)["id"]
        self.move(who, iid, "OFR")
        if target == "OFR":
            return quotation_id
        if via_ung:
            self.move(
                who,
                iid,
                "UNG",
                {
                    "negotiation_reason": "price",
                    "discussion": "asked for 7% discount",
                    "next_action": "revise offer",
                },
            )
            if target == "UNG":
                return quotation_id
            self.move(
                who,
                iid,
                "FFO",
                {"final_quotation_id": quotation_id, "agreed_terms": "5% discount, net 30"},
            )
        else:
            self.move(
                who, iid, "FFO", {"offer_acknowledged": True, "next_action": "follow up for PO"}
            )
        return quotation_id

    # --- scenarios -----------------------------------------------------------------------

    def bulk(self) -> None:
        print("\n== customers")
        for i, data in enumerate(CUSTOMERS):
            who = ["sales", "ops", "manager"][i % 3]
            self.customer_ids.append(self.customer(who, data)["id"])

        print("\n== one inquiry resting at every stage (sales)")
        for i, stage in enumerate(["UCC", *self.PATH]):
            inquiry = self.inquiry(
                "sales",
                f"resting at {stage}",
                customer_id=self.customer_ids[i],
                estimated_amount=str(50000 * (i + 1)),
            )
            self.walk("sales", inquiry["id"], stage, products=1 + i % 3)

        print("\n== FFO reached the short way (OFR -> FFO, offer acknowledged)")
        inquiry = self.inquiry("ops", "OFR->FFO direct", customer_id=self.customer_ids[7])
        self.walk("ops", inquiry["id"], "FFO", via_ung=False, products=2)

        print("\n== every activity channel and status, all lookup codes")
        inquiry = self.inquiry(
            "sales",
            "activity showcase",
            customer_id=self.customer_ids[8],
            requirement="Evaluate options for new warehouse roof",
        )
        for channel in self.codes["CHANNEL"]:
            for status in ("COMPLETED", "PLANNED"):
                when = ts(-1) if status == "COMPLETED" else ts(3)
                self.activity(
                    "sales",
                    inquiry["id"],
                    channel,
                    status=status,
                    occurred_at=when,
                    followup_due_at=ts(5) if status == "PLANNED" else None,
                )
        for code in self.codes["RESPONSE"]:
            self.activity(
                "sales",
                inquiry["id"],
                "CALL",
                response_code=code,
                label=f"call with response {code}",
            )
        for code in self.codes["FOLLOWUP_ACTION"]:
            self.activity(
                "sales",
                inquiry["id"],
                "CALL",
                followup_action_code=code,
                label=f"follow-up action {code}",
            )
        for code in self.codes["ACTIVITY"]:
            self.activity(
                "sales", inquiry["id"], "VISIT", activity_code=code, label=f"activity {code}"
            )

        print("\n== repeat customer: second inquiry for an existing customer")
        self.inquiry(
            "sales",
            "repeat order",
            customer_id=self.customer_ids[0],
            estimated_amount="275000",
            requirement="Second plant expansion",
        )

        print("\n== inquiries created with a brand-new customer inline")
        for name in ("Inline Customer Pvt Ltd", "Walk-in Prospect"):
            self.inquiry(
                "sales",
                f"inline customer {name}",
                customer={"name": name, "city": "Vadodara", "state": "Gujarat"},
            )

        print("\n== manager assigns ownership to other people")
        for owner in ("sales", "ops"):
            if self.u[owner].id:
                self.inquiry(
                    "manager",
                    f"owned by {owner}",
                    customer_id=self.customer_ids[9],
                    owner_id=self.u[owner].id,
                )

        print("\n== field employee's own inquiry list (none of sales')")
        self.u["field"].get("/inquiries", "field lists own inquiries")

    def rules(self) -> None:
        sales, manager, admin = self.u["sales"], self.u["manager"], self.u["admin"]

        print("\n== CFM approved by manager")
        inquiry = self.inquiry(
            "sales", "won order", customer_id=self._cid(1), estimated_amount="480000"
        )
        q = self.walk("sales", inquiry["id"], "FFO", products=2)
        request = self.close(
            "sales",
            inquiry["id"],
            "CFM",
            {
                "order_reference": f"PO-{self.tag}-001",
                "confirmed_amount": "455000",
                "approval_evidence": "signed PO received",
                "final_quotation_id": q,
            },
        )
        self.decide("manager", request["id"], "approve")
        won = sales.get(f"/inquiries/{inquiry['id']}", "won inquiry is closed CFM").json()
        CHECKS.record(
            "CFM stored outcome + order",
            won["outcome"] == "CFM" and won["order_reference"] == f"PO-{self.tag}-001",
        )

        print("\n== CFM rejected by manager (stays at FFO)")
        inquiry = self.inquiry("sales", "CFM rejected", customer_id=self._cid(2))
        self.walk("sales", inquiry["id"], "FFO")
        request = self.close(
            "sales",
            inquiry["id"],
            "CFM",
            {
                "order_reference": "PO-UNSIGNED",
                "confirmed_amount": "1000",
                "approval_evidence": "verbal only",
            },
        )
        self.decide("manager", request["id"], "reject")
        after = sales.get(f"/inquiries/{inquiry['id']}", "rejected CFM stays open").json()
        CHECKS.record(
            "rejected CFM keeps FFO / NA", (after["stage"], after["outcome"]) == ("FFO", "NA")
        )

        print("\n== CFM pending review (shows in the review queue)")
        inquiry = self.inquiry("sales", "CFM awaiting review", customer_id=self._cid(3))
        self.walk("sales", inquiry["id"], "FFO")
        pending = self.close(
            "sales",
            inquiry["id"],
            "CFM",
            {
                "order_reference": f"PO-{self.tag}-PEND",
                "confirmed_amount": "99000",
                "approval_evidence": "PO scan attached",
            },
        )
        queue = manager.get(
            "/transitions",
            "manager review queue (status=pending lower-case)",
            params={"status": "pending"},
        ).json()
        CHECKS.record("pending CFM is in the queue", any(r["id"] == pending["id"] for r in queue))

        print("\n== CFM refused before FFO")
        inquiry = self.inquiry("sales", "CFM too early", customer_id=self._cid(4))
        self.close(
            "sales",
            inquiry["id"],
            "CFM",
            {"order_reference": "X"},
            expect=422,
            label="CFM from UCC refused",
        )

        print("\n== LOS from UCC: needs 7 calls, reason and remark")
        inquiry = self.inquiry("sales", "lost at cold calling", customer_id=self._cid(5))
        r = self.close("sales", inquiry["id"], "LOS", {}, expect=422, label="LOS without evidence")
        CHECKS.record(
            "missing tasks listed",
            set(r.get("missing_tasks", []))
            >= {"eligible_calls_7", "reason_code", "closure_remark"},
            str(r),
        )
        self.calls("sales", inquiry["id"], 7)
        request = self.close(
            "sales",
            inquiry["id"],
            "LOS",
            {"reason_code": "not interested", "closure_remark": "no budget this year"},
        )
        self.decide("manager", request["id"], "approve")

        print("\n== CNL from OFR, approved")
        inquiry = self.inquiry("sales", "cancelled after offer", customer_id=self._cid(6))
        self.walk("sales", inquiry["id"], "OFR")
        request = self.close(
            "sales",
            inquiry["id"],
            "CNL",
            {"reason_code": "COST", "closure_remark": "customer postponed project"},
        )
        self.decide("manager", request["id"], "approve")

        print("\n== LOS from UNG, every close reason used")
        for i, reason in enumerate(self.codes["CLOSE_REASON"]):
            inquiry = self.inquiry("ops", f"lost: {reason}", customer_id=self._cid(10 + i))
            self.walk("ops", inquiry["id"], "I&M")
            request = self.close(
                "ops",
                inquiry["id"],
                "LOS",
                {"reason_code": reason, "closure_remark": f"lost: {reason.lower()}"},
            )
            if i % 2 == 0:
                self.decide("manager", request["id"], "approve", label=f"approve LOS {reason}")

        print("\n== reopen a closed inquiry (needs crm.inquiry.reopen)")
        inquiry = self.inquiry("sales", "lost then reopened", customer_id=self._cid(11))
        self.walk("sales", inquiry["id"], "I&M")
        request = self.close(
            "sales",
            inquiry["id"],
            "LOS",
            {"reason_code": "FINANCE", "closure_remark": "funds frozen"},
        )
        self.decide("manager", request["id"], "approve")
        body = {
            "target_stage": "I&M",
            "reason": "funds released",
            "expected_version": self.version("sales", inquiry["id"]),
        }
        sales.post(f"/inquiries/{inquiry['id']}/reopen", "sales cannot reopen", 403, json=body)
        reopened = manager.post(
            f"/inquiries/{inquiry['id']}/reopen", "manager reopens", 200, json=body
        ).json()
        CHECKS.record(
            "reopened is open at I&M",
            (reopened.get("outcome"), reopened.get("stage")) == ("NA", "I&M"),
        )

        print("\n== no self-approval, even for a reviewer")
        inquiry = self.inquiry("manager", "manager's own deal", customer_id=self._cid(12))
        self.calls("manager", inquiry["id"], 7)
        request = self.close(
            "manager",
            inquiry["id"],
            "CNL",
            {"reason_code": "SERVICE", "closure_remark": "duplicate inquiry"},
        )
        self.decide(
            "manager",
            request["id"],
            "approve",
            expect=403,
            label="manager cannot approve own request",
        )
        self.decide("admin", request["id"], "approve", label="admin (higher level) approves")

        print("\n== reviewer must outrank requester")
        inquiry = self.inquiry("sales", "ops tries to review", customer_id=self._cid(13))
        self.calls("sales", inquiry["id"], 7)
        request = self.close(
            "sales",
            inquiry["id"],
            "LOS",
            {"reason_code": "DELIVERY TIMMING", "closure_remark": "late"},
        )
        self.decide(
            "ops", request["id"], "approve", expect=403, label="ops lacks review permission"
        )
        self.decide("manager", request["id"], "approve")

        print("\n== gates and illegal moves")
        inquiry = self.inquiry("sales", "gate checks", customer_id=self._cid(14))
        iid = inquiry["id"]
        r = self.move("sales", iid, "UFA", expect=422, label="UFA with 0 calls refused").json()
        CHECKS.record(
            "UFA lists eligible_calls_7", "eligible_calls_7" in r.get("missing_tasks", [])
        )
        self.calls("sales", iid, 7)
        r = self.move("sales", iid, "UFA", expect=422, label="UFA without follow-up refused").json()
        CHECKS.record(
            "UFA lists followup_activity", r.get("missing_tasks") == ["followup_activity"]
        )
        self.move("sales", iid, "FFO", expect=422, label="skip UCC -> FFO refused")
        req = sales.get(f"/inquiries/{iid}/requirements", "requirements checklist").json()
        CHECKS.record("requirements lists targets", bool(req))

        print("\n== voiding activities")
        call = self.activity("sales", iid, "CALL", remark="wrong customer called")
        sales.post(
            f"/inquiries/{iid}/activities/{call['id']}/void",
            "void activity",
            200,
            json={"reason": "logged on wrong inquiry"},
        )
        sales.post(
            f"/inquiries/{iid}/activities/{call['id']}/void",
            "void twice refused",
            409,
            json={"reason": "again"},
        )

        print("\n== optimistic locking")
        v = self.version("sales", iid)
        sales.patch(
            f"/inquiries/{iid}",
            "update with current version",
            json={"expected_version": v, "requirement": "updated requirement"},
        )
        sales.patch(
            f"/inquiries/{iid}",
            "stale version refused",
            409,
            json={"expected_version": v, "requirement": "lost update"},
        )

        print("\n== quotation versions (draft + sent)")
        inquiry = self.inquiry("sales", "two quotation versions", customer_id=self._cid(15))
        self.walk("sales", inquiry["id"], "FFI")
        lines = [{**line, "unit_price": "9999"} for line in self.product_lines(1)]
        sales.patch(
            f"/inquiries/{inquiry['id']}",
            "add products",
            json={
                "expected_version": self.version("sales", inquiry["id"]),
                "products": self.product_lines(1),
            },
        )
        self.quotation("sales", inquiry["id"], lines, send=False)
        self.quotation("sales", inquiry["id"], [{**lines[0], "unit_price": "9500"}])
        qs = sales.get(f"/inquiries/{inquiry['id']}/quotations", "list quotations").json()
        CHECKS.record(
            "two quotation versions",
            sorted(q["status"] for q in qs) == ["DRAFT", "SENT"],
            str([q["status"] for q in qs]),
        )

        print("\n== validation errors")
        sales.post(
            "/inquiries",
            "both customer and customer_id refused",
            422,
            json={"customer_id": self._cid(0), "customer": {"name": "x"}},
        )
        sales.post(
            "/inquiries",
            "unknown source code refused",
            422,
            json={"customer_id": self._cid(0), "source_code": "CARRIER PIGEON"},
        )
        sales.post(
            "/customers",
            "bad email refused",
            422,
            json={"name": "Bad Mail", "email": "not-an-email"},
        )
        sales.post(
            f"/inquiries/{iid}/activities",
            "unknown channel refused",
            422,
            json={"channel": "TELEPATHY", "execution_status": "COMPLETED", "occurred_at": ts()},
        )
        sales.get("/inquiries/00000000-0000-0000-0000-000000000000", "unknown inquiry", 404)

        print("\n== permissions")
        self.u["field"].post(
            "/customers", "field cannot create customers", 403, json={"name": "Nope"}
        )
        self.u["hr"].post(
            "/inquiries", "hr cannot create inquiries", 403, json={"customer_id": self._cid(0)}
        )
        self.u["field"].get(f"/inquiries/{iid}", "field cannot read sales' inquiry", (403, 404))
        self.u["hr"].get(f"/inquiries/{iid}", "hr (list.all) reads sales' inquiry")
        bare = httpx.Client(verify=VERIFY, timeout=30).get(f"{sales.base}/crm/crm/inquiries")
        CHECKS.record("no token -> 401", bare.status_code == 401, str(bare.status_code))

        print("\n== masters administration (admin)")
        code = f"TRADE FAIR {self.tag}"
        admin.post("/masters/source", f"add SOURCE {code}", json={"code": code.lower()})
        listed = [v["code"] for v in sales.get("/masters/SOURCE", "list SOURCE").json()]
        CHECKS.record("new code stored upper-case", code in listed)
        admin.patch(f"/masters/SOURCE/{code}", "deactivate it", json={"is_active": False})
        sales.post(
            "/inquiries",
            "inactive code refused",
            422,
            json={"customer_id": self._cid(0), "source_code": code},
        )
        sales.post("/masters/source", "sales cannot edit masters", 403, json={"code": "X"})
        admin.post(
            "/masters/products",
            f"add product DDD-{self.tag}",
            json={
                "name": f"DDD-{self.tag}",
                "duty": "EXTRA HEAVY",
                "allowed_units": ["nos", "set"],
            },
        )

        print("\n== fallbacks")
        for path in (
            "/masters/source",
            "/masters/sources",
            "/masters/follow-up-action",
            "/masters/Application-Type",
        ):
            sales.get(path, f"lenient group {path}")
        sales.get(f"{sales.base}/crm/masters/source", "path without the doubled /crm")
        sales.get("/masters/nonsense", "unknown group still 404", 404)

        print("\n== reports")
        for group_by in (
            "stage",
            "owner",
            "source",
            "city",
            "state",
            "application_type",
            "product",
        ):
            manager.get(
                "/reports/inquiries", f"report by {group_by}", params={"group_by": group_by}
            )
        sales.get("/reports/inquiries", "sales report (own only)")
        self.u["field"].get("/reports/inquiries", "field report (own only)")
        manager.get("/inquiries", "filter: stage=ffo lower-case", params={"stage": "ffo"})
        manager.get("/inquiries", "filter: outcome=lost alias", params={"outcome": "lost"})

    def _cid(self, i: int) -> str:
        if not self.customer_ids:
            self.customer_ids = [
                c["id"]
                for c in self.u["sales"]
                .get("/customers", "load customers", params={"limit": 200})
                .json()["items"]
            ]
        return self.customer_ids[i % len(self.customer_ids)]


# --- complaints --------------------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)
HANDLERS = ("sales", "ops", "manager")


class ComplaintSeeder(Seeder):
    """Complaint management scenarios (spec 2026-12-23). Every call is a check."""

    def __init__(self, users: dict[str, User], tag: str) -> None:
        super().__init__(users, tag)
        self.by_id = {u.id: u for u in users.values() if u.id}
        self.categories = {
            c["code"]: c
            for c in users["manager"]
            .get("/complaint-categories", "list complaint categories")
            .json()
        }

    # --- helpers ---------------------------------------------------------------------

    def cfm_sale(self, i: int, products: int = 2) -> dict:
        inquiry = self.inquiry("sales", f"sale for complaints #{i}", customer_id=self._cid(20 + i))
        self.walk("sales", inquiry["id"], "FFO", via_ung=False, products=products)
        request = self.close(
            "sales",
            inquiry["id"],
            "CFM",
            {
                "order_reference": f"PO-{self.tag}-C{i}",
                "confirmed_amount": "125000",
                "approval_evidence": "PO received",
            },
        )
        self.decide("manager", request["id"], "approve")
        sale = self.u["sales"].get(f"/inquiries/{inquiry['id']}", "read confirmed sale").json()
        return sale

    def ticket(
        self, who: str, label: str, sale: dict | None, code: str, expect=201, headers=None, **fields
    ) -> dict:
        body = {
            "customer_id": sale["customer"]["id"] if sale else self._cid(0),
            "category_id": self.categories[code]["id"],
            "subject": label,
            "description": f"{label} [seed {self.tag}]",
            "source_channel": self.next_code("COMPLAINT_CHANNEL"),
        }
        if sale:
            body["sale_id"] = sale["id"]
            if self.categories[code]["complaint_type"] == "PRODUCT":
                body["product_id"] = sale["products"][0]["product_id"]
                body["sale_line_id"] = sale["products"][0]["id"]
        body.update(fields)
        return (
            self.u[who]
            .post("/complaints", f"complaint: {label}", expect, json=body, headers=headers or {})
            .json()
        )

    def owner(self, ticket: dict) -> User:
        return self.by_id.get(ticket.get("assigned_employee_id")) or self.u["manager"]

    def cver(self, who: User, tid: str) -> int:
        return who.get(f"/complaints/{tid}", "read complaint").json()["version"]

    def cmove(self, who: User, tid: str, phase: str, expect=200, **extra) -> dict:
        return who.post(
            f"/complaints/{tid}/transitions",
            f"complaint → {phase}",
            expect,
            json={"target_phase": phase, "expected_version": self.cver(who, tid), **extra},
        ).json()

    def cpatch(self, who: User, tid: str, label: str, expect=200, **fields) -> dict:
        return who.patch(
            f"/complaints/{tid}",
            label,
            expect,
            json={"expected_version": self.cver(who, tid), **fields},
        ).json()

    def cfeedback(self, who: User, tid: str, accepted: bool, rating=None, expect=200) -> dict:
        return who.post(
            f"/complaints/{tid}/feedback",
            f"feedback accepted={accepted}",
            expect,
            json={
                "response": "Customer confirms it works" if accepted else "Still faulty",
                "rating": rating,
                "resolution_accepted": accepted,
                "received_at": ts(-0.01),
                "expected_version": self.cver(who, tid),
            },
        ).json()

    def work_to_feedback(self, tid: str, who: User) -> None:
        self.cmove(who, tid, "problem")
        self.cpatch(
            who,
            tid,
            "investigation notes",
            problem_notes="Inspected on site",
            root_cause="Loose wiring at the terminal block",
        )
        self.cmove(who, tid, "solution")
        self.cpatch(
            who,
            tid,
            "solution details",
            solution_details="Rewired and tested",
            resolution_communicated_at=ts(-0.02),
        )
        self.cmove(who, tid, "feedback")

    def settings_version(self) -> int:
        return (
            self.u["manager"]
            .get("/complaint-settings", "read complaint settings")
            .json()["version"]
        )

    def switch(self, enabled: bool) -> None:
        self.u["manager"].patch(
            "/complaint-settings",
            f"auto-assignment {'ON' if enabled else 'OFF'}",
            json={"auto_assignment_enabled": enabled, "expected_version": self.settings_version()},
        )

    # --- scenarios ---------------------------------------------------------------------

    def run(self) -> None:
        manager, field = self.u["manager"], self.u["field"]
        print("\n== complaints: handler profiles, category mappings, switch ON")
        for seq, name in enumerate(HANDLERS, start=1):
            if self.u[name].id:
                manager.call(
                    "PUT",
                    f"/complaint-settings/handlers/{self.u[name].id}",
                    200,
                    f"handler profile {name}",
                    json={"display_name": name, "is_available": True, "assignment_sequence": seq},
                )
        handler_ids = [self.u[n].id for n in HANDLERS if self.u[n].id]
        for code, category in self.categories.items():
            manager.patch(
                f"/complaint-categories/{category['id']}",
                f"map handlers to {code}",
                json={"handler_ids": handler_ids},
            )
        if not manager.get("/complaint-settings", "read switch").json()["auto_assignment_enabled"]:
            self.switch(True)
        manager.post(
            "/complaint-categories",
            "add category",
            (201, 409),
            json={
                "code": "noise complaint",
                "name": "Noise complaint",
                "complaint_type": "product",
                "handler_ids": handler_ids,
            },
        )

        print("\n== complaints: confirmed sales to complain about")
        sales = [self.cfm_sale(i, products=1 + i % 3) for i in range(3)]

        print("\n== complaints: auto-routed tickets in every category")
        tickets = []
        for i, code in enumerate(self.categories):
            sale = sales[i % len(sales)] if code != "OTHER" else None
            t = self.ticket("field", f"{code.lower().replace('_', ' ')} report", sale, code)
            CHECKS.record(f"{code} routed AUTO", t.get("assignment_mode") == "AUTO", str(t)[:200])
            tickets.append(t)

        print("\n== complaints: manual owner / ignored owner / missing sale")
        manual = self.ticket(
            "manager",
            "manual to ops",
            sales[0],
            "INSTALLATION_ISSUE",
            assigned_employee_id=self.u["ops"].id,
        )
        CHECKS.record("manual owner kept", manual.get("assignment_mode") == "MANUAL")
        ignored = self.ticket(
            "field",
            "field picks owner",
            sales[1],
            "DELIVERY_DELAY",
            assigned_employee_id=self.u["ops"].id,
        )
        CHECKS.record("field's owner choice ignored", ignored.get("assignment_mode") == "AUTO")
        no_sale = self.ticket(
            "field",
            "invoice lost",
            None,
            "BILLING",
            customer_id=sales[2]["customer"]["id"],
            missing_sale_reason="customer cannot find the invoice",
        )
        r = self.cmove(self.owner(no_sale), no_sale["id"], "PROBLEM", expect=422)
        CHECKS.record("missing sale blocks PROBLEM", r.get("missing_tasks") == ["sale"], str(r))
        self.cpatch(field, no_sale["id"], "creator links the sale later", sale_id=sales[2]["id"])
        self.cmove(self.owner(no_sale), no_sale["id"], "PROBLEM")

        print("\n== complaints: idempotent create")
        key = {"Idempotency-Key": f"seed-{self.tag}-{uuid.uuid4().hex[:12]}"}
        first = self.ticket("field", "idempotent", sales[0], "WRONG_PRODUCT", headers=key)
        again = self.ticket(
            "field", "idempotent", sales[0], "WRONG_PRODUCT", expect=200, headers=key
        )
        CHECKS.record("replay returns same ticket", first.get("id") == again.get("id"))
        self.ticket(
            "field", "idempotent changed", sales[0], "WRONG_PRODUCT", expect=409, headers=key
        )

        print("\n== complaints: full lifecycle with a failed fix, attachment, closure")
        t = tickets[0]
        who = self.owner(t)
        who.post(
            f"/complaints/{t['id']}/attachments",
            "attach photo",
            201,
            files={"file": ("defect.png", PNG, "image/png")},
        )
        who.post(
            f"/complaints/{t['id']}/attachments",
            "spoofed file refused",
            422,
            files={"file": ("defect.jpg", b"<html>not an image</html>", "image/jpeg")},
        )
        self.work_to_feedback(t["id"], who)
        back = self.cfeedback(who, t["id"], False, rating=2)
        CHECKS.record(
            "unaccepted feedback → PROBLEM cycle 2",
            (back.get("phase"), back.get("cycle_no")) == ("PROBLEM", 2),
            str(back)[:200],
        )
        self.cpatch(
            who,
            t["id"],
            "second investigation",
            problem_notes="Faulty relay",
            root_cause="Relay batch defect",
        )
        self.cmove(who, t["id"], "solution")
        self.cpatch(
            who,
            t["id"],
            "second solution",
            solution_details="Relay replaced",
            resolution_communicated_at=ts(-0.01),
        )
        self.cmove(who, t["id"], "feedback")
        closed = self.cfeedback(who, t["id"], True, rating=4)
        CHECKS.record("accepted feedback closes", closed.get("status") == "CLOSED")
        self.cpatch(who, t["id"], "closed ticket rejects edits", expect=409, serial_no="X")

        print("\n== complaints: reopen and re-close")
        body = {"reason": "fault returned", "expected_version": self.cver(manager, t["id"])}
        self.u["sales"].post(f"/complaints/{t['id']}/reopen", "sales cannot reopen", 403, json=body)
        reopened = manager.post(
            f"/complaints/{t['id']}/reopen", "manager reopens", 200, json=body
        ).json()
        CHECKS.record(
            "reopened → PROBLEM, credit removed",
            (reopened.get("phase"), reopened.get("credited_employee_id")) == ("PROBLEM", None),
        )
        self.cpatch(who, t["id"], "third investigation", problem_notes="Again", root_cause="Wear")
        self.cmove(who, t["id"], "solution")
        self.cpatch(
            who,
            t["id"],
            "third solution",
            solution_details="Unit replaced",
            resolution_communicated_at=ts(-0.01),
        )
        self.cmove(who, t["id"], "feedback")
        self.cfeedback(who, t["id"], True, rating=5)

        print("\n== complaints: more closed tickets (every rating), some left mid-way")
        for i, t in enumerate(tickets[1:5]):
            who = self.owner(t)
            self.work_to_feedback(t["id"], who)
            self.cfeedback(who, t["id"], True, rating=1 + i)
        self.cmove(self.owner(tickets[5]), tickets[5]["id"], "problem")

        print("\n== complaints: gates")
        g = tickets[6] if len(tickets) > 6 else manual
        who = self.owner(g)
        self.cmove(who, g["id"], "problem")
        r = self.cmove(who, g["id"], "solution", expect=422)
        CHECKS.record(
            "SOLUTION lists missing notes",
            r.get("missing_tasks") == ["problem_notes", "root_cause"],
            str(r),
        )
        self.cmove(who, g["id"], "feedback", expect=422)

        print("\n== complaints: reassignment")
        manager.post(
            f"/complaints/{manual['id']}/assign",
            "reassign without reason refused",
            422,
            json={
                "assigned_employee_id": self.u["sales"].id,
                "expected_version": self.cver(manager, manual["id"]),
            },
        )
        manager.post(
            f"/complaints/{manual['id']}/assign",
            "reassign to sales",
            200,
            json={
                "assigned_employee_id": self.u["sales"].id,
                "reason": "ops on leave",
                "expected_version": self.cver(manager, manual["id"]),
            },
        )
        field.post(
            f"/complaints/{manual['id']}/assign",
            "field cannot assign",
            403,
            json={"mode": "AUTO", "expected_version": self.cver(manager, manual["id"])},
        )

        print("\n== complaints: switch OFF → unassigned queue → reroute")
        self.switch(False)
        queued = [
            self.ticket("field", f"queued #{i}", sales[i % 3], "FUNCTIONAL_DEFECT")
            for i in range(3)
        ]
        CHECKS.record(
            "switch OFF leaves unassigned",
            all(q.get("assignment_mode") == "UNASSIGNED" for q in queued),
        )
        manager.post("/complaint-settings/reroute-unassigned", "reroute refused while OFF", 409)
        self.switch(True)
        done = manager.post("/complaint-settings/reroute-unassigned", "reroute backlog", 200).json()
        CHECKS.record("backlog routed", done.get("still_unassigned") == 0, str(done))

        print("\n== complaints: validation and permissions")
        other_customer = self._cid(5)
        self.ticket(
            "field",
            "sale of another customer",
            sales[0],
            "FUNCTIONAL_DEFECT",
            expect=422,
            customer_id=other_customer,
        )
        open_inquiry = self.inquiry("sales", "not a sale", customer_id=self._cid(6))
        self.ticket(
            "field",
            "non-CFM sale refused",
            None,
            "DELIVERY_DELAY",
            expect=422,
            customer_id=self._cid(6),
            sale_id=open_inquiry["id"],
        )
        self.ticket(
            "field",
            "future reported_at refused",
            sales[0],
            "BILLING",
            expect=422,
            reported_at=ts(3),
        )
        self.u["hr"].post(
            "/complaints", "hr cannot create complaints", 403, json={"customer_id": self._cid(0)}
        )
        self.u["sales"].patch(
            "/complaint-settings",
            "sales cannot flip the switch",
            403,
            json={"auto_assignment_enabled": False, "expected_version": 1},
        )
        self.u["sales"].post(
            "/complaint-categories",
            "sales cannot add categories",
            403,
            json={"code": "X", "name": "X", "complaint_type": "SALES"},
        )

        print("\n== complaints: history, customer view, reports, fallbacks")
        manager.get(f"/complaints/{tickets[0]['id']}/history", "ticket history")
        manager.get(f"/complaints/{tickets[0]['id']}/feedback", "feedback cycles")
        manager.get(f"/complaints/{tickets[0]['id']}/assignments", "assignment history")
        customer = sales[0]["customer"]["id"]
        all_rows = self.u["hr"].get(f"/customers/{customer}/complaints", "hr customer view")
        own_rows = field.get(f"/customers/{customer}/complaints", "field customer view")
        CHECKS.record("customer view scoped", own_rows.json()["total"] <= all_rows.json()["total"])
        for group_by in ("category", "product", "customer", "channel", "assignee", "month"):
            manager.get(
                "/reports/complaints",
                f"complaint report by {group_by}",
                params={"group_by": group_by},
            )
        self.u["sales"].get("/reports/complaints", "sales complaint report (own)")
        field.get("/reports/complaints", "field has no complaint report", 403)
        manager.get("/complaints", "list unassigned (lenient)", params={"phase": "problem"})
        manager.get(f"{manager.base}/crm/crm/complaints", "complaints on the canonical /crm path")


# --- ACM role grants ---------------------------------------------------------------------


def grant_roles(base: str, admin: User, accounts: dict) -> None:
    print("\n== granting CRM permissions to the test roles")
    acm = f"{base}/acm/access-control"
    perms = {
        p["name"]: p["id"]
        for p in admin.get(f"{acm}/permissions", "list ACM permissions").json()
        if p["name"].startswith("crm.")
    }
    for role, names in ROLE_PERMISSIONS.items():
        role_id = accounts.get(role, {}).get("role_id")
        if not role_id:
            continue
        have = {
            p["name"]
            for p in admin.get(
                f"{acm}/roles/{role_id}/permissions", f"read {role} permissions"
            ).json()
        }
        for name in names:
            if name in have:
                continue
            admin.call(
                "PUT",
                f"{acm}/roles/{role_id}/permissions/{perms[name]}",
                (200, 204),
                f"grant {name} to {role}",
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="e.g. https://HOST/backend/lets")
    parser.add_argument("--accounts", required=True)
    parser.add_argument("--insecure", action="store_true", help="skip TLS verification")
    parser.add_argument("--grant-roles", action="store_true")
    parser.add_argument("--only-checks", action="store_true")
    parser.add_argument("--only-complaints", action="store_true")
    args = parser.parse_args()

    accounts = json.loads(open(args.accounts, encoding="utf-8").read())
    base = args.base.rstrip("/")
    verify = not args.insecure
    global VERIFY
    VERIFY = verify
    users = {name: User(base, name, acc, verify) for name, acc in accounts.items()}
    if args.grant_roles:
        grant_roles(base, users["admin"], accounts)

    tag = datetime.now(UTC).strftime("%m%d%H%M")
    if not args.only_complaints:
        seeder = Seeder(users, tag)
        if not args.only_checks:
            seeder.bulk()
        seeder.rules()
    ComplaintSeeder(users, tag).run()

    print(f"\n{CHECKS.passed} passed, {len(CHECKS.failed)} failed")
    for name in CHECKS.failed:
        print(f"  FAIL {name}")
    sys.exit(1 if CHECKS.failed else 0)


if __name__ == "__main__":
    main()
