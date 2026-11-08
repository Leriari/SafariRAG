from sqlalchemy import select

from app.models import Anomaly, RateSheet
from app.seed import counts, seed_all


def test_seed_is_idempotent(db, settings):
    before = counts(db)
    after = seed_all(db, settings)
    assert before == after
    assert after["properties"] == 8
    assert after["rate_sheets"] == 10  # 8 rack 2026 + 2 contract 2025
    assert after["component_tariffs"] == 5


def test_seed_statuses_and_anomalies(db):
    sheets = db.scalars(select(RateSheet)).all()
    assert all(s.status == "approved" for s in sheets)
    assert sum(1 for s in sheets if s.kind == "contract") == 2
    assert all(s.owner_tenant_id for s in sheets if s.kind == "contract")
    nyali_missing = db.scalar(select(Anomaly).where(Anomaly.code == "MISSING_VALUE"))
    assert nyali_missing.severity == "error" and nyali_missing.resolved
