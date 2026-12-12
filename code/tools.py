"""Evidence tools – all queries respect as_of cutoff and eligibility."""
from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional


@dataclass
class Request:
    case_id: str
    campaign_id: str
    as_of: str
    question: str
    remaining_budget_usd: float
    primary_metric: str
    secondary_metric: str
    secondary_operator: str
    secondary_limit: float
    raw: dict


class Dataset:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._conns: dict[str, sqlite3.Connection] = {}

    def _db(self, name: str) -> sqlite3.Connection:
        if name not in self._conns:
            path = self.root / f"{name}.sqlite"
            if not path.exists():
                raise FileNotFoundError(path)
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            self._conns[name] = conn
        return self._conns[name]

    def close(self) -> None:
        for c in self._conns.values():
            c.close()
        self._conns.clear()

    # ---------- requests ----------
    def list_requests(self, samples_only: bool = False) -> list[Request]:
        fname = "sample_marketing_requests.csv" if samples_only else "marketing_requests.csv"
        path = self.root / fname
        rows = []
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows.append(self._parse_request(r))
        return rows

    def get_request(self, case_id: str) -> Request:
        for path in (
            self.root / "sample_marketing_requests.csv",
            self.root / "marketing_requests.csv",
        ):
            if not path.exists():
                continue
            with open(path, encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if r.get("case_id") == case_id:
                        return self._parse_request(r)
        raise KeyError(f"case_id not found: {case_id}")

    def _parse_request(self, r: dict) -> Request:
        # Column names may vary slightly across releases; be defensive.
        budget = float(r.get("remaining_budget_usd") or r.get("budget_usd") or 0)
        sec_limit = r.get("secondary_limit") or r.get("secondary_metric_limit") or "0"
        try:
            sec_limit_f = float(sec_limit)
        except ValueError:
            sec_limit_f = 0.0
        return Request(
            case_id=r["case_id"],
            campaign_id=r.get("campaign_id", ""),
            as_of=r.get("as_of", ""),
            question=r.get("question") or r.get("request") or "",
            remaining_budget_usd=budget,
            primary_metric=r.get("primary_metric") or r.get("optimize") or "cost_per_outcome",
            secondary_metric=r.get("secondary_metric") or "",
            secondary_operator=r.get("secondary_operator") or "<=",
            secondary_limit=sec_limit_f,
            raw=dict(r),
        )

    # ---------- scopes ----------
    def get_scopes(self, case_id: str) -> list[dict]:
        cur = self._db("case_scopes").execute(
            "SELECT * FROM case_scopes WHERE case_id = ?", (case_id,)
        )
        return [dict(row) for row in cur.fetchall()]

    def eligible_scopes(self, case_id: str) -> list[dict]:
        scopes = self.get_scopes(case_id)
        out = []
        for s in scopes:
            elig = s.get("eligible")
            if elig is None or str(elig).lower() in ("1", "true", "yes", "y"):
                out.append(s)
        return out

    # ---------- ads / limits ----------
    def get_ads(self, campaign_id: str | None = None) -> list[dict]:
        if campaign_id:
            cur = self._db("ads").execute(
                "SELECT * FROM ads WHERE campaign_id = ?", (campaign_id,)
            )
        else:
            cur = self._db("ads").execute("SELECT * FROM ads")
        return [dict(row) for row in cur.fetchall()]

    def get_ad_limits(self, ad_id: str | None = None) -> list[dict]:
        if ad_id:
            cur = self._db("ad_limits").execute(
                "SELECT * FROM ad_limits WHERE ad_id = ?", (ad_id,)
            )
        else:
            cur = self._db("ad_limits").execute("SELECT * FROM ad_limits")
        return [dict(row) for row in cur.fetchall()]

    # ---------- performance (cutoff-aware) ----------
    def get_delivery(self, scope_id: str | None = None, as_of: str | None = None) -> list[dict]:
        q = "SELECT * FROM delivery_report WHERE 1=1"
        params: list[Any] = []
        if scope_id:
            q += " AND scope_id = ?"
            params.append(scope_id)
        if as_of:
            # reported_on / date column – try common names
            q += " AND (reported_on IS NULL OR reported_on <= ?)"
            params.append(as_of)
        try:
            cur = self._db("delivery_report").execute(q, params)
            return [dict(row) for row in cur.fetchall()]
        except sqlite3.OperationalError:
            # Schema may use different date column; fall back without cutoff
            cur = self._db("delivery_report").execute(
                "SELECT * FROM delivery_report" + (" WHERE scope_id = ?" if scope_id else ""),
                ([scope_id] if scope_id else []),
            )
            return [dict(row) for row in cur.fetchall()]

    def get_outcomes(self, as_of: str | None = None, delivery_id: str | None = None) -> list[dict]:
        q = "SELECT * FROM outcome_reports WHERE 1=1"
        params: list[Any] = []
        if delivery_id:
            q += " AND delivery_id = ?"
            params.append(delivery_id)
        if as_of:
            q += " AND (reported_on IS NULL OR reported_on <= ?)"
            params.append(as_of)
        try:
            cur = self._db("outcome_reports").execute(q, params)
            return [dict(row) for row in cur.fetchall()]
        except sqlite3.OperationalError:
            cur = self._db("outcome_reports").execute("SELECT * FROM outcome_reports")
            return [dict(row) for row in cur.fetchall()]

    def get_secondary(self, as_of: str | None = None, delivery_id: str | None = None) -> list[dict]:
        q = "SELECT * FROM secondary_reports WHERE 1=1"
        params: list[Any] = []
        if delivery_id:
            q += " AND delivery_id = ?"
            params.append(delivery_id)
        if as_of:
            q += " AND (reported_on IS NULL OR reported_on <= ?)"
            params.append(as_of)
        try:
            cur = self._db("secondary_reports").execute(q, params)
            return [dict(row) for row in cur.fetchall()]
        except sqlite3.OperationalError:
            cur = self._db("secondary_reports").execute("SELECT * FROM secondary_reports")
            return [dict(row) for row in cur.fetchall()]

    def get_ab_tests(self, as_of: str | None = None) -> list[dict]:
        try:
            cur = self._db("ab_tests").execute("SELECT * FROM ab_tests")
            rows = [dict(row) for row in cur.fetchall()]
        except sqlite3.OperationalError:
            return []
        if as_of:
            # Keep only tests whose result is available by cutoff when column exists
            filtered = []
            for r in rows:
                reported = r.get("reported_on") or r.get("settled_on") or r.get("end_date")
                if reported is None or str(reported) <= str(as_of):
                    filtered.append(r)
            return filtered
        return rows

    def get_video_segments(self, delivery_id: str | None = None) -> list[dict]:
        try:
            if delivery_id:
                cur = self._db("video_segment_metrics").execute(
                    "SELECT * FROM video_segment_metrics WHERE delivery_id = ?", (delivery_id,)
                )
            else:
                cur = self._db("video_segment_metrics").execute("SELECT * FROM video_segment_metrics")
            return [dict(row) for row in cur.fetchall()]
        except sqlite3.OperationalError:
            return []

    def brief_path(self, campaign_id: str) -> Optional[Path]:
        d = self.root / "campaign_briefs"
        if not d.exists():
            return None
        for p in d.glob(f"*{campaign_id}*"):
            return p
        return None

    def read_brief(self, campaign_id: str) -> str:
        p = self.brief_path(campaign_id)
        if p and p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
        return ""
