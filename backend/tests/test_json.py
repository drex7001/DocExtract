from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from docextract import jsonutil
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.ids import uuid7
from docextract.orgs.models import Organization
from docextract.responses import DecimalJSONResponse

from .conftest import unique_slug


def test_decimals_are_written_verbatim() -> None:
    payload = {"unit_price": Decimal("12.50"), "big": Decimal("12345678901234567890.123456789"), "exp": Decimal("1E+2")}
    assert jsonutil.dumps(payload) == b'{"unit_price":12.50,"big":12345678901234567890.123456789,"exp":1E+2}'


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_non_finite_decimals_are_rejected(value: Decimal) -> None:
    with pytest.raises(TypeError):
        jsonutil.dumps({"x": value})


def test_loads_parses_floats_as_decimal_and_rejects_nan() -> None:
    parsed = jsonutil.loads('{"amount": 125.00, "qty": 10, "rate": 0.1}')
    assert parsed == {"amount": Decimal("125.00"), "qty": 10, "rate": Decimal("0.1")}
    assert isinstance(parsed["amount"], Decimal)
    assert str(parsed["amount"]) == "125.00"
    with pytest.raises(ValueError, match="NaN"):
        jsonutil.loads('{"x": NaN}')


def test_datetimes_uuids_and_models() -> None:
    value = uuid.UUID(int=1)
    out = jsonutil.dumps({"at": datetime(2026, 9, 28, 10, 0, 9, tzinfo=UTC), "id": value})
    assert out == b'{"at":"2026-09-28T10:00:09Z","id":"00000000-0000-0000-0000-000000000001"}'


def test_response_class_keeps_money_exact() -> None:
    response = DecimalJSONResponse({"total": Decimal("165.20")})
    assert response.body == b'{"total":165.20}'


async def test_money_round_trips_through_jsonb_byte_exact(admin_db: Database, app_db: Database) -> None:
    org_id = uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Organization(id=org_id, name="Acme", slug=unique_slug()))

    money = {"line_items": [{"amount": Decimal("125.00"), "unit_price": Decimal("12.50")}], "total": Decimal("165.20")}
    async with tenant_session(app_db, org_id) as session:
        organization = await session.get(Organization, org_id)
        assert organization is not None
        organization.settings = money  # written through the engine's json_serializer
    async with tenant_session(app_db, org_id) as session:
        raw = (await session.execute(text("SELECT settings::text FROM organizations"))).scalar_one()
    assert raw == '{"total": 165.20, "line_items": [{"amount": 125.00, "unit_price": 12.50}]}'
    async with tenant_session(app_db, org_id) as session:
        stored = (await session.execute(select(Organization.settings))).scalar_one()

    assert stored == money
    assert isinstance(stored["total"], Decimal)
    # jsonb orders keys (shorter first); the digits come back exactly as written.
    assert DecimalJSONResponse(stored).body == b'{"total":165.20,"line_items":[{"amount":125.00,"unit_price":12.50}]}'
