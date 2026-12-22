from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from os_crm.integration import (
    CRMIngestRejected,
    DarActivity,
    DarCorrectionEvent,
    DarCustomer,
    DarSalesEvent,
    DarVoidEvent,
    get_customer,
    get_inquiry,
    get_masters,
    ingest_dar_correction,
    ingest_dar_sales,
    search_customers,
    void_dar_activity,
)
from os_crm.model import Activity, Customer, Inquiry


def _activity(**overrides) -> DarActivity:
    data = {
        "channel": "CALL",
        "execution_status": "COMPLETED",
        "activity_code": "DEMO",
        "response_code": "WARM",
        "remark": "interested",
        "occurred_at": datetime.now(UTC),
    }
    data.update(overrides)
    return DarActivity(**data)


def _new_lead(reporter, **overrides) -> DarSalesEvent:
    dar_id = uuid4()
    data = {
        "event_id": str(dar_id),
        "dar_entry_id": dar_id,
        "reporter_id": reporter,
        "lead_type": "new",
        "customer": DarCustomer(name="Acme", city="Surat", state="Gujarat"),
        "source_code": "SELF GENERATED",
        "application_type_code": "INDUSTRIAL",
        "requirement": "pumps",
        "activity": _activity(),
    }
    data.update(overrides)
    return DarSalesEvent(**data)


def _old_lead(reporter, customer_id, **overrides) -> DarSalesEvent:
    dar_id = uuid4()
    data = {
        "event_id": str(dar_id),
        "dar_entry_id": dar_id,
        "reporter_id": reporter,
        "lead_type": "old",
        "customer_id": customer_id,
        "activity": _activity(),
    }
    data.update(overrides)
    return DarSalesEvent(**data)


async def _count(env, model) -> int:
    async with env.crm() as db:
        return int(await db.scalar(select(func.count()).select_from(model)))


async def test_new_lead_creates_customer_inquiry_activity(env) -> None:
    sales = env.users["sales"]
    event = _new_lead(sales)
    result = await ingest_dar_sales(event)
    assert (result.stage, result.outcome, result.replayed) == ("UCC", "NA", False)
    assert result.activity_id is not None

    customer = await get_customer(result.customer_id)
    assert customer.name == "Acme" and customer.customer_no.startswith("CUS-")
    inquiry = await get_inquiry(result.inquiry_id)
    assert inquiry.owner_id == sales
    async with env.crm() as db:
        row = await db.get(Inquiry, result.inquiry_id)
        assert row.origin == "DAR"
        assert row.source_dar_entry_id == event.dar_entry_id
        assert row.site_city == "Surat"

    # Replay: same receipt, nothing new.
    again = await ingest_dar_sales(event)
    assert again.replayed is True
    assert again.inquiry_id == result.inquiry_id
    assert await _count(env, Inquiry) == 1
    assert await _count(env, Activity) == 1

    # Same id, different payload: conflict.
    changed = event.model_copy(update={"requirement": "different"})
    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(changed)
    assert error.value.code == "event_conflict"


async def test_new_lead_validation_writes_nothing(env) -> None:
    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(
            _new_lead(env.users["sales"], application_type_code="NA", activity=_activity(response_code="MEH"))
        )
    assert error.value.code == "validation"
    assert "application_type_code" in error.value.field_errors
    assert await _count(env, Customer) == 0
    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(_new_lead(env.users["sales"], activity=_activity(response_code="MEH")))
    assert error.value.field_errors == {"response_code": "'MEH' is not an active RESPONSE value."}
    assert await _count(env, Customer) == 0


async def test_old_lead_goes_to_latest_open_inquiry_of_owner(env) -> None:
    sales, sales2 = env.users["sales"], env.users["sales2"]
    first = await ingest_dar_sales(_new_lead(sales))
    follow_up = await ingest_dar_sales(_old_lead(sales, first.customer_id))
    assert follow_up.inquiry_id == first.inquiry_id
    assert follow_up.activity_id != first.activity_id

    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(_old_lead(sales2, first.customer_id))
    assert error.value.code == "not_inquiry_owner"
    # A manager with manage.all may log on it.
    ok = await ingest_dar_sales(_old_lead(env.users["manager"], first.customer_id))
    assert ok.inquiry_id == first.inquiry_id

    # Ingestion never moves the stage.
    assert (await get_inquiry(first.inquiry_id)).stage == "UCC"

    async with env.crm() as db:
        customer = Customer(customer_no="CUS-999999", name="Lonely", origin="CRM", is_active=True)
        db.add(customer)
        await db.commit()
        lonely = customer.id
    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(_old_lead(sales, lonely))
    assert error.value.code == "no_open_inquiry"
    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(_old_lead(sales, uuid4()))
    assert error.value.code == "not_found"


async def test_closed_inquiry_rejects_dar_activity(env) -> None:
    first = await ingest_dar_sales(_new_lead(env.users["sales"]))
    async with env.crm() as db:
        inquiry = await db.get(Inquiry, first.inquiry_id)
        inquiry.outcome = "LOS"
        await db.commit()
    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_sales(_old_lead(env.users["sales"], first.customer_id))
    assert error.value.code == "no_open_inquiry"


async def test_correction_and_void(env) -> None:
    sales = env.users["sales"]
    intake = _new_lead(sales)
    first = await ingest_dar_sales(intake)
    follow = _old_lead(sales, first.customer_id)
    second = await ingest_dar_sales(follow)

    corrected = await ingest_dar_correction(
        DarCorrectionEvent(
            event_id=f"{follow.dar_entry_id}:1",
            dar_entry_id=follow.dar_entry_id,
            reporter_id=sales,
            activity=_activity(response_code="HOT", remark="very keen"),
        )
    )
    async with env.crm() as db:
        old = await db.get(Activity, second.activity_id)
        new = await db.get(Activity, corrected.activity_id)
        assert old.superseded_by_id == new.id and new.supersedes_id == old.id
        assert new.response_code == "HOT"

    with pytest.raises(CRMIngestRejected) as error:
        await ingest_dar_correction(
            DarCorrectionEvent(
                event_id=f"{follow.dar_entry_id}:2",
                dar_entry_id=follow.dar_entry_id,
                reporter_id=env.users["sales2"],
                activity=_activity(),
            )
        )
    assert error.value.code == "forbidden"

    voided = await void_dar_activity(
        DarVoidEvent(
            event_id=f"{follow.dar_entry_id}:void",
            dar_entry_id=follow.dar_entry_id,
            reporter_id=sales,
            reason="DAR deleted",
        )
    )
    async with env.crm() as db:
        assert (await db.get(Activity, voided.activity_id)).is_voided is True

    with pytest.raises(CRMIngestRejected) as error:
        await void_dar_activity(
            DarVoidEvent(
                event_id=f"{intake.dar_entry_id}:void",
                dar_entry_id=intake.dar_entry_id,
                reporter_id=sales,
                reason="x",
            )
        )
    assert error.value.code == "intake_dar_locked"


async def test_caller_session_is_not_committed(env) -> None:
    async with env.crm() as db:
        result = await ingest_dar_sales(_new_lead(env.users["sales"]), session=db)
        assert result.inquiry_id is not None
        await db.rollback()
    assert await _count(env, Inquiry) == 0

    # A rejection inside a caller's session rolls back only CRM's savepoint.
    async with env.crm() as db:
        db.add(Customer(customer_no="CUS-777777", name="Caller row", origin="CRM", is_active=True))
        await db.flush()
        with pytest.raises(CRMIngestRejected):
            await ingest_dar_sales(
                _new_lead(env.users["sales"], activity=_activity(channel="PIGEON")), session=db
            )
        await db.commit()
    assert await _count(env, Customer) == 1
    assert await _count(env, Inquiry) == 0


async def test_read_helpers(env) -> None:
    await ingest_dar_sales(_new_lead(env.users["sales"]))
    found = await search_customers("acm")
    assert [c.name for c in found] == ["Acme"]
    masters = await get_masters()
    assert [m.code for m in masters["CHANNEL"]] == ["CALL", "WHATSAPP_MSG", "EMAIL", "VISIT", "MEETING"]
    assert await get_customer(uuid4()) is None
