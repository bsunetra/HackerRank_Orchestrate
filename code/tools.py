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
    success_event: str
    outcome_value_usd: Optional[float]
    incentive_cost_usd: Optional[float]
    secondary_metric: str
    secondary_operator: str
    secondary_limit: float
    raw: dict


class Dataset:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._conns: dict[str, sqlite3.Connection] = {}
        self._table_cols: dict[str, list[str]] = {}

    def _db(self, name: str) -> sqlite3.Connection:
        if name not in self._conns:
            path = self.root / f"{name}.sqlite"
            if not path.exists():
                raise FileNotFoundError(path)
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            self._conns[name] = conn
        return self._conns[name]

    def columns(self, db_name: str, table: str | None = None) -> list[str]:
        key = f"{db_name}:{table or db_name}"
        if key in self._table_cols:
            return self._table_cols[key]
        conn = self._db(db_name)
        t = table or self.table_name(db_name)
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()]
        self._table_cols[key] = cols
        return cols

    def table_name(self, db_name: str) -> str:
        conn = self._db(db_name)
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        names = [r[0] for r in rows if not r[0].startswith("sqlite_")]
        return names[0] if names else db_name

    def close(self) -> None:
        for c in self._conns.values():
            c.close()
        self._conns.clear()

    def list_requests(self, samples_only: bool = False) -> list[Request]:
        fname = "sample_marketing_requests.csv" if samples_only else "marketing_requests.csv"
        path = self.root / fname
        with open(path, encoding="utf-8") as f:
            return [self._parse_request(r) for r in csv.DictReader(f)]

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
        def fnum(*keys, default=0.0):
            for k in keys:
                if k in r and r[k] not in (None, ""):
                    try:
                        return float(r[k])
                    except ValueError:
                        pass
            return default

        budget = fnum("budget_usd", "remaining_budget_usd", default=0.0)
        sec_limit = fnum("secondary_limit_pct", "secondary_limit", default=0.0)

        def opt_num(*keys):
            for k in keys:
                if k in r and str(r[k]).strip() != "":
                    try:
                        return float(r[k])
                    except ValueError:
                        pass
            return None

        objective = (r.get("objective") or r.get("primary_metric") or "cost_per_outcome").strip()
        return Request(
            case_id=r["case_id"],
            campaign_id=r.get("campaign_id", ""),
            as_of=(r.get("as_of") or "").strip(),
            question=r.get("question") or "",
            remaining_budget_usd=budget,
            primary_metric=objective,
            success_event=(r.get("success_event") or "").strip(),
            outcome_value_usd=opt_num("outcome_value_usd"),
            incentive_cost_usd=opt_num("incentive_cost_usd"),
            secondary_metric=(r.get("secondary_metric") or "").strip(),
            secondary_operator=(r.get("secondary_operator") or "<=").strip(),
            secondary_limit=sec_limit,
            raw=dict(r),
        )

    def get_scopes(self, case_id: str) -> list[dict]:
        t = self.table_name("case_scopes")
        cur = self._db("case_scopes").execute(
            f"SELECT * FROM {t} WHERE case_id = ?", (case_id,)
        )
        return [dict(row) for row in cur.fetchall()]

    def eligible_scopes(self, case_id: str) -> list[dict]:
        out = []
        for s in self.get_scopes(case_id):
            elig = s.get("eligible")
            if elig is None:
                out.append(s)
            elif isinstance(elig, (int, float)) and int(elig) == 1:
                out.append(s)
            elif str(elig).lower() in ("1", "true", "yes", "y"):
                out.append(s)
        return out

    def get_ads(self, campaign_id: str | None = None) -> list[dict]:
        t = self.table_name("ads")
        if campaign_id:
            cur = self._db("ads").execute(
                f"SELECT * FROM {t} WHERE campaign_id = ?", (campaign_id,)
            )
        else:
            cur = self._db("ads").execute(f"SELECT * FROM {t}")
        return [dict(row) for row in cur.fetchall()]

    def get_ad_limits(self, ad_id: str | None = None) -> list[dict]:
        t = self.table_name("ad_limits")
        if ad_id:
            cur = self._db("ad_limits").execute(
                f"SELECT * FROM {t} WHERE ad_id = ?", (ad_id,)
            )
        else:
            cur = self._db("ad_limits").execute(f"SELECT * FROM {t}")
        return [dict(row) for row in cur.fetchall()]

    def _query(self, db_name: str, where: str = "1=1", params: list | None = None) -> list[dict]:
        t = self.table_name(db_name)
        params = params or []
        cur = self._db(db_name).execute(f"SELECT * FROM {t} WHERE {where}", params)
        return [dict(row) for row in cur.fetchall()]

    def get_delivery(
        self,
        scope_id: str | None = None,
        as_of: str | None = None,
        ad_id: str | None = None,
    ) -> list[dict]:
        clauses = ["1=1"]
        params: list[Any] = []
        if scope_id:
            clauses.append("scope_id = ?")
            params.append(scope_id)
        if ad_id:
            clauses.append("ad_id = ?")
            params.append(ad_id)
        # delivery_date is the activity date; keep rows on/before as_of
        if as_of:
            clauses.append("(delivery_date IS NULL OR delivery_date <= ?)")
            params.append(as_of)
        return self._query("delivery_report", " AND ".join(clauses), params)

    def get_outcomes(
        self,
        as_of: str | None = None,
        delivery_id: str | None = None,
        ad_id: str | None = None,
        scope_id: str | None = None,
    ) -> list[dict]:
        clauses = ["1=1"]
        params: list[Any] = []
        if delivery_id:
            clauses.append("delivery_id = ?")
            params.append(delivery_id)
        if as_of:
            clauses.append("(reported_on IS NULL OR reported_on <= ?)")
            params.append(as_of)
        return self._query("outcome_reports", " AND ".join(clauses), params)

    def get_secondary(
        self,
        as_of: str | None = None,
        delivery_id: str | None = None,
        ad_id: str | None = None,
        scope_id: str | None = None,
        metric_name: str | None = None,
    ) -> list[dict]:
        clauses = ["1=1"]
        params: list[Any] = []
        if delivery_id:
            clauses.append("delivery_id = ?")
            params.append(delivery_id)
        if metric_name:
            clauses.append("metric = ?")
            params.append(metric_name)
        if as_of:
            clauses.append("(reported_on IS NULL OR reported_on <= ?)")
            params.append(as_of)
        return self._query("secondary_reports", " AND ".join(clauses), params)

    def get_ab_tests(self, as_of: str | None = None, campaign_id: str | None = None) -> list[dict]:
        rows = self._query("ab_tests")
        if as_of:
            rows = [
                r
                for r in rows
                if not r.get("reported_on") or str(r.get("reported_on")) <= str(as_of)
            ]
        return rows

    def get_video_segments(self, delivery_id: str | None = None) -> list[dict]:
        if delivery_id:
            return self._query("video_segment_metrics", "delivery_id = ?", [delivery_id])
        return self._query("video_segment_metrics")

    def read_brief(self, campaign_id: str) -> str:
        d = self.root / "campaign_briefs"
        if not d.exists():
            return ""
        for p in d.glob(f"*{campaign_id}*"):
            if p.is_file():
                return p.read_text(encoding="utf-8", errors="replace")
        return ""
