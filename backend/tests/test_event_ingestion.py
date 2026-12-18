import json
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

import app.services.event_ingestion as ingestion
from app.core.database import engine as dev_engine
from app.models.audit import ActorType, AuditLog
from app.models.base import DataSource
from app.models.event import EventProcessingStatus, PaymentEvent
from app.models.merchant import Merchant
from app.services.event_ingestion import (
    MAX_RAW_PAYLOAD_BYTES,
    SUPPORTED_EVENT_TYPES,
    IngestionError,
    IngestionOutcome,
    InvalidEventIdError,
    SignatureNotVerifiedError,
    UnknownMerchantError,
    get_event_by_event_id,
    ingest_event,
    mark_event_failed,
)

# Deliberately duplicated from conftest.py so a change there cannot silently
# widen what these tests are allowed to touch.
TEST_DB_NAME = "recovery_brain_test"

SIM = DataSource.SIMULATION
RZP = DataSource.RAZORPAY
RECEIVED = EventProcessingStatus.RECEIVED
PROCESSED = EventProcessingStatus.PROCESSED
FAILED = EventProcessingStatus.FAILED
IGNORED = EventProcessingStatus.IGNORED
_UNSET = object()


@pytest.fixture(autouse=True)
def _only_the_test_database(test_engine):
    """Every test in this file must run against recovery_brain_test, never dev."""
    assert test_engine.url.database == TEST_DB_NAME
    assert test_engine.url.database != dev_engine.url.database


# ---------------------------------------------------------------- builders


def ts() -> int:
    return int(time.time())


def eid() -> str:
    return f"evt_{uuid.uuid4().hex[:12]}"


def payment_body(event: str = "payment.captured", **overrides) -> dict:
    status = {"payment.authorized": "authorized", "payment.captured": "captured",
              "payment.failed": "failed"}[event]
    entity = {
        "id": "pay_TEST1",
        "order_id": "order_TEST1",
        "amount": 50000,
        "currency": "INR",
        "status": status,
        "method": "upi",
        "vpa": "rahul.sharma@okhdfc",
        "email": "rahul@example.com",
        "contact": "+919876543210",
    }
    if status == "failed":
        entity.update(
            error_code="BAD_REQUEST_ERROR",
            error_description="Payment failed because the UPI collect request expired",
            error_source="customer",
            error_step="payment_authorization",
            error_reason="payment_expired",
        )
    entity.update(overrides)
    return {"entity": "event", "event": event, "created_at": ts(),
            "payload": {"payment": {"entity": entity}}}


def order_paid_body(**overrides) -> dict:
    order = {"id": "order_TEST1", "amount": 50000, "amount_paid": 50000,
             "currency": "INR", "status": "paid"}
    order.update(overrides)
    return {
        "entity": "event", "event": "order.paid", "created_at": ts(),
        "payload": {
            "order": {"entity": order},
            "payment": {"entity": {"id": "pay_TEST1", "order_id": "order_TEST1",
                                   "amount": 50000, "currency": "INR", "status": "captured"}},
        },
    }


def refund_body(**overrides) -> dict:
    refund = {"id": "rfnd_TEST1", "payment_id": "pay_TEST1", "amount": 10000,
              "currency": "INR", "status": "processed"}
    refund.update(overrides)
    return {
        "entity": "event", "event": "refund.processed", "created_at": ts(),
        "payload": {
            "refund": {"entity": refund},
            "payment": {"entity": {"id": "pay_TEST1", "order_id": "order_TEST1",
                                   "email": "refund.person@example.com"}},
        },
    }


BUILDERS = {
    "payment.authorized": lambda: payment_body("payment.authorized"),
    "payment.captured": lambda: payment_body("payment.captured"),
    "payment.failed": lambda: payment_body("payment.failed"),
    "order.paid": order_paid_body,
    "refund.processed": refund_body,
}


# ----------------------------------------------------------------- helpers


def make_merchant(db: Session) -> Merchant:
    merchant = Merchant(
        business_name="Ingest Test",
        email=f"ing-{uuid.uuid4().hex[:10]}@test-demo.in",
        password_hash="x",
    )
    db.add(merchant)
    db.commit()  # in the test fixture this only releases a savepoint
    return merchant


def ingest(db, merchant, body, *, event_id=None, source=SIM,
           signature_verified=None, event_type=_UNSET):
    return ingest_event(
        db,
        merchant_id=merchant.id,
        source=source,
        event_id=event_id or eid(),
        event_type=body["event"] if event_type is _UNSET else event_type,
        payload=body,
        signature_verified=signature_verified,
    )


def event_rows(db, merchant_id) -> list[PaymentEvent]:
    return list(db.scalars(
        select(PaymentEvent)
        .where(PaymentEvent.merchant_id == merchant_id)
        .execution_options(populate_existing=True)
    ))


def audit_rows(db, merchant_id) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.merchant_id == merchant_id)))


def audit_counts(db, merchant_id) -> Counter:
    # Counter, not a list: all rows in one test transaction share the same now().
    return Counter(a.action for a in audit_rows(db, merchant_id))


def set_status(db, merchant_id, event_pk, status) -> None:
    db.execute(
        update(PaymentEvent)
        .where(PaymentEvent.merchant_id == merchant_id, PaymentEvent.id == event_pk)
        .values(processing_status=status)
        .execution_options(synchronize_session=False)
    )
    db.commit()


# --------------------------------------------- fixture isolation (no leaks)


def test_service_commit_stays_inside_the_fixture_transaction(db_session, test_engine):
    m = make_merchant(db_session)
    ingest(db_session, m, payment_body(), event_id="evt_iso_1")
    assert get_event_by_event_id(db_session, m.id, "evt_iso_1") is not None
    assert db_session.get_bind().engine.url.database == TEST_DB_NAME

    # The service called commit(), yet an independent connection sees nothing:
    # that commit only released a SAVEPOINT inside the fixture's outer transaction.
    with Session(test_engine) as other:
        assert other.scalar(
            select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event_id == "evt_iso_1")
        ) == 0
        assert other.scalar(
            select(func.count()).select_from(Merchant).where(Merchant.id == m.id)
        ) == 0


def test_nothing_reaches_the_development_database(db_session):
    marker = f"evt_leakcheck_{uuid.uuid4().hex}"
    m = make_merchant(db_session)
    ingest(db_session, m, payment_body(), event_id=marker)
    table = PaymentEvent.__table__
    with dev_engine.connect() as conn:
        leaked = conn.execute(
            select(func.count()).select_from(table).where(table.c.event_id == marker)
        ).scalar_one()
    assert leaked == 0


def test_service_rollback_only_unwinds_its_own_savepoint(db_session):
    m = make_merchant(db_session)
    first = ingest(db_session, m, payment_body(), event_id="evt_sp_1")
    # A refused call rolls back inside the service...
    with pytest.raises(InvalidEventIdError):
        ingest_event(db_session, merchant_id=m.id, source=SIM, event_id="  ",
                     event_type="payment.captured", payload=payment_body())
    # ...but earlier committed work in the same fixture transaction survives.
    assert db_session.get(Merchant, m.id) is not None
    assert get_event_by_event_id(db_session, m.id, "evt_sp_1").id == first.event_pk


# ------------------------------------------------------------ valid events


def test_valid_event_is_accepted_and_stored(db_session):
    m = make_merchant(db_session)
    body = payment_body("payment.captured")
    result = ingest(db_session, m, body, event_id="evt_valid_1")

    assert result.outcome is IngestionOutcome.ACCEPTED
    assert result.processing_status is RECEIVED
    assert result.delivery_count == 1
    assert result.needs_processing is True

    row = get_event_by_event_id(db_session, m.id, "evt_valid_1")
    assert row is not None and row.id == result.event_pk
    assert row.merchant_id == m.id
    assert row.source is SIM
    assert row.signature_verified is None
    assert row.event_type == "payment.captured"
    assert row.razorpay_payment_id == "pay_TEST1"
    assert row.razorpay_order_id == "order_TEST1"
    assert row.occurred_at.timestamp() == body["created_at"]
    assert row.payload["schema"] == 1
    assert row.payload["payment"]["amount_paise"] == 50000
    assert isinstance(row.payload["payment"]["amount_paise"], int)
    assert row.payload["payment"]["method"] == "upi"
    assert audit_counts(db_session, m.id) == {"event.received": 1}
    audit = audit_rows(db_session, m.id)[0]
    assert audit.actor_type is ActorType.SYSTEM and audit.entity_id == row.id


@pytest.mark.parametrize("event_type", sorted(SUPPORTED_EVENT_TYPES))
def test_every_supported_event_type_is_accepted(db_session, event_type):
    m = make_merchant(db_session)
    result = ingest(db_session, m, BUILDERS[event_type]())
    assert result.outcome is IngestionOutcome.ACCEPTED
    assert result.event_type == event_type


def test_event_type_falls_back_to_body_when_not_passed(db_session):
    m = make_merchant(db_session)
    result = ingest(db_session, m, payment_body("payment.captured"), event_type=None)
    assert result.outcome is IngestionOutcome.ACCEPTED
    assert result.event_type == "payment.captured"


def test_explicit_event_type_is_used_when_body_has_no_event_field(db_session):
    m = make_merchant(db_session)
    body = payment_body("payment.captured")
    body.pop("event")
    result = ingest(db_session, m, body, event_type="payment.captured")
    assert result.outcome is IngestionOutcome.ACCEPTED
    assert result.event_type == "payment.captured"


def test_matching_event_types_with_stray_whitespace_are_accepted(db_session):
    m = make_merchant(db_session)
    result = ingest(db_session, m, payment_body("payment.captured"),
                    event_type="  payment.captured ")
    assert result.outcome is IngestionOutcome.ACCEPTED


# ---------------------------- event_type vs payload["event"] consistency


def test_caller_cannot_label_a_failed_payment_as_captured(db_session):
    m = make_merchant(db_session)
    body = payment_body("payment.failed")  # body says failed, status failed
    result = ingest(db_session, m, body, event_id="evt_label_1", event_type="payment.captured")

    assert result.outcome is IngestionOutcome.REJECTED
    assert result.needs_processing is False
    assert result.reason == "validation: event_type does not match payload event"

    row = get_event_by_event_id(db_session, m.id, "evt_label_1")
    assert row.processing_status is FAILED
    assert row.event_type == "invalid"  # neither claimed name is trusted
    assert "payment" not in row.payload  # normalized payment data was not stored
    assert row.payload.get("validation_failed") is True
    assert audit_counts(db_session, m.id) == {"event.validation_failed": 1}


@pytest.mark.parametrize(
    "explicit,body_event",
    [
        ("payment.captured", "payment.failed"),
        ("payment.dispute.created", "payment.captured"),  # not "ignored": it is a conflict
        ("payment.captured", "payment.dispute.created"),
        ("refund.processed", "order.paid"),
    ],
)
def test_any_disagreement_between_label_and_payload_is_a_failure(db_session, explicit, body_event):
    m = make_merchant(db_session)
    body = payment_body("payment.captured")
    body["event"] = body_event
    result = ingest(db_session, m, body, event_type=explicit)
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reason == "validation: event_type does not match payload event"
    assert result.needs_processing is False


@pytest.mark.parametrize("declared", [123, ["payment.captured"], {"a": 1}, True])
def test_non_string_payload_event_is_a_failure(db_session, declared):
    m = make_merchant(db_session)
    body = payment_body("payment.captured")
    body["event"] = declared
    result = ingest(db_session, m, body, event_type="payment.captured")
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reason == "validation: invalid payload event"


def test_relabelled_redelivery_cannot_change_a_stored_event(db_session):
    m = make_merchant(db_session)
    good = payment_body("payment.captured")
    first = ingest(db_session, m, good, event_id="evt_relabel_1")

    liar = payment_body("payment.failed")
    again = ingest(db_session, m, liar, event_id="evt_relabel_1", event_type="payment.captured")

    assert again.outcome is IngestionOutcome.DUPLICATE
    assert again.event_pk == first.event_pk
    assert again.event_type == "payment.captured"
    row = get_event_by_event_id(db_session, m.id, "evt_relabel_1")
    assert row.event_type == "payment.captured"
    assert row.payload["payment"]["status"] == "captured"
    assert row.delivery_count == 2
    assert len(event_rows(db_session, m.id)) == 1


# ----------------------------------------------------------- payload privacy


def test_failed_payment_keeps_only_allowlisted_error_metadata(db_session):
    m = make_merchant(db_session)
    ingest(db_session, m, payment_body("payment.failed"), event_id="evt_fail_1")
    error = get_event_by_event_id(db_session, m.id, "evt_fail_1").payload["payment"]["error"]
    assert error == {
        "code": "BAD_REQUEST_ERROR",
        "source": "customer",
        "step": "payment_authorization",
        "reason": "payment_expired",
    }
    assert "description" not in error


def test_free_text_error_fields_are_never_stored(db_session):
    m = make_merchant(db_session)
    body = payment_body(
        "payment.failed",
        error_code="weird code rahul@example.com",
        error_description="Customer rahul@example.com card 4111111111111111 declined",
        error_source="customer",
        error_step="payment_authorization",
        error_reason="customer rahul@example.com cancelled",
    )
    ingest(db_session, m, body, event_id="evt_priv_err_1")
    row = get_event_by_event_id(db_session, m.id, "evt_priv_err_1")
    assert row.payload["payment"]["error"] == {
        "code": "other", "source": "customer",
        "step": "payment_authorization", "reason": "other",
    }
    stored = json.dumps(row.payload)
    for forbidden in ("rahul", "4111", "declined", "cancelled", "weird code"):
        assert forbidden not in stored


def test_error_metadata_is_omitted_when_the_gateway_sent_none(db_session):
    m = make_merchant(db_session)
    body = payment_body("payment.failed")
    entity = _entity(body)
    for key in ("error_code", "error_description", "error_source", "error_step", "error_reason"):
        entity.pop(key)
    ingest(db_session, m, body, event_id="evt_noerr_1")
    assert "error" not in get_event_by_event_id(db_session, m.id, "evt_noerr_1").payload["payment"]


def test_error_values_are_normalized_case_insensitively(db_session):
    m = make_merchant(db_session)
    body = payment_body("payment.failed", error_code="gateway_error", error_source="BANK")
    ingest(db_session, m, body, event_id="evt_norm_1")
    error = get_event_by_event_id(db_session, m.id, "evt_norm_1").payload["payment"]["error"]
    assert error["code"] == "GATEWAY_ERROR" and error["source"] == "bank"


def test_refund_is_stored_at_the_path_the_refund_index_uses(db_session):
    m = make_merchant(db_session)
    ingest(db_session, m, refund_body(), event_id="evt_refund_1")
    row = get_event_by_event_id(db_session, m.id, "evt_refund_1")
    assert row.payload["refund"]["id"] == "rfnd_TEST1"
    assert row.payload["refund"]["amount_paise"] == 10000
    assert row.razorpay_payment_id == "pay_TEST1"
    assert row.razorpay_order_id == "order_TEST1"
    assert "refund.person@example.com" not in json.dumps(row.payload)


def test_pii_and_secrets_are_not_stored(db_session):
    m = make_merchant(db_session)
    body = payment_body(
        "payment.captured",
        card={"id": "card_secret1", "network": "Visa", "last4": "1111",
              "number": "4111111111111111", "name": "Rahul Sharma"},
    )
    ingest(db_session, m, body, event_id="evt_pii_1")
    row = get_event_by_event_id(db_session, m.id, "evt_pii_1")
    stored = json.dumps(row.payload)
    for forbidden in ("rahul@example.com", "+919876543210", "rahul.sharma",
                      "4111111111111111", "Rahul Sharma", "card_secret1"):
        assert forbidden not in stored
    assert row.payload["payment"]["vpa_masked"] == "ra***@okhdfc"
    assert row.payload["payment"]["card_last4"] == "1111"
    assert row.payload["payment"]["card_network"] == "Visa"


def test_free_form_bank_and_card_network_values_are_dropped(db_session):
    m = make_merchant(db_session)
    body = payment_body(
        "payment.captured",
        bank="HDFC rahul@example.com",
        card={"network": "Visa rahul@example.com", "last4": "12345"},
    )
    ingest(db_session, m, body, event_id="evt_freeform_1")
    block = get_event_by_event_id(db_session, m.id, "evt_freeform_1").payload["payment"]
    assert "bank" not in block
    assert "card_network" not in block
    assert "card_last4" not in block
    assert "rahul" not in json.dumps(block)


def test_clean_bank_code_is_kept(db_session):
    m = make_merchant(db_session)
    ingest(db_session, m, payment_body("payment.captured", bank="HDFC"), event_id="evt_bank_1")
    assert get_event_by_event_id(db_session, m.id, "evt_bank_1").payload["payment"]["bank"] == "HDFC"


def test_unknown_method_maps_to_other(db_session):
    m = make_merchant(db_session)
    ingest(db_session, m, payment_body(method="paylater"), event_id="evt_method_1")
    assert get_event_by_event_id(db_session, m.id, "evt_method_1").payload["payment"]["method"] == "other"


# ------------------------------------------------------------- duplicates


def test_duplicate_delivery_increments_count_and_creates_no_new_row(db_session):
    m = make_merchant(db_session)
    original = payment_body("payment.captured")
    different = payment_body("payment.captured", amount=99999)

    first = ingest(db_session, m, original, event_id="evt_dup_1")
    second = ingest(db_session, m, different, event_id="evt_dup_1")
    third = ingest(db_session, m, original, event_id="evt_dup_1")

    assert [r.outcome for r in (first, second, third)] == [
        IngestionOutcome.ACCEPTED, IngestionOutcome.DUPLICATE, IngestionOutcome.DUPLICATE,
    ]
    assert [r.delivery_count for r in (first, second, third)] == [1, 2, 3]
    assert len({first.event_pk, second.event_pk, third.event_pk}) == 1
    # Never processed twice: an unfinished event is still just "needs processing".
    assert all(r.needs_processing for r in (first, second, third))

    rows = event_rows(db_session, m.id)
    assert len(rows) == 1
    assert rows[0].delivery_count == 3
    # The first payload wins; a later delivery cannot overwrite it.
    assert rows[0].payload["payment"]["amount_paise"] == 50000
    assert audit_counts(db_session, m.id) == {"event.received": 1, "event.redelivered": 2}


def test_duplicate_of_a_processed_event_is_final(db_session):
    m = make_merchant(db_session)
    body = payment_body()
    first = ingest(db_session, m, body, event_id="evt_done_1")
    set_status(db_session, m.id, first.event_pk, PROCESSED)

    again = ingest(db_session, m, body, event_id="evt_done_1")
    assert again.outcome is IngestionOutcome.DUPLICATE
    assert again.processing_status is PROCESSED
    assert again.needs_processing is False
    assert again.delivery_count == 2
    assert audit_counts(db_session, m.id) == {"event.received": 1, "event.duplicate_ignored": 1}


@pytest.mark.parametrize(
    "event_type,payload",
    [("payment.dispute.created", {"anything": 1}),
     ("payment.captured", {"entity": "event", "payload": {}, "created_at": 1})],
    ids=["ignored_event", "validation_failed_event"],
)
def test_duplicate_of_ignored_or_invalid_event_is_final(db_session, event_type, payload):
    m = make_merchant(db_session)
    kwargs = dict(merchant_id=m.id, source=SIM, event_id="evt_final_1",
                  event_type=event_type, payload=payload)
    first = ingest_event(db_session, **kwargs)
    again = ingest_event(db_session, **kwargs)
    assert first.outcome in (IngestionOutcome.IGNORED, IngestionOutcome.REJECTED)
    assert again.outcome is IngestionOutcome.DUPLICATE
    assert again.needs_processing is False
    assert again.delivery_count == 2
    assert len(event_rows(db_session, m.id)) == 1


def test_event_id_is_trimmed_before_deduplication(db_session):
    m = make_merchant(db_session)
    a = ingest(db_session, m, payment_body(), event_id="evt_trim_1")
    b = ingest(db_session, m, payment_body(), event_id="  evt_trim_1  ")
    assert b.outcome is IngestionOutcome.DUPLICATE and b.event_pk == a.event_pk


# ------------------------------------------------------- tenant isolation


def test_same_event_id_under_different_merchants_is_independent(db_session):
    a, b = make_merchant(db_session), make_merchant(db_session)
    ra = ingest(db_session, a, payment_body(), event_id="evt_shared_1")
    rb = ingest(db_session, b, payment_body(), event_id="evt_shared_1")
    assert ra.outcome is rb.outcome is IngestionOutcome.ACCEPTED
    assert ra.event_pk != rb.event_pk

    ingest(db_session, a, payment_body(), event_id="evt_shared_1")  # duplicate for A only
    assert get_event_by_event_id(db_session, a.id, "evt_shared_1").delivery_count == 2
    assert get_event_by_event_id(db_session, b.id, "evt_shared_1").delivery_count == 1
    assert len(event_rows(db_session, a.id)) == len(event_rows(db_session, b.id)) == 1
    assert audit_counts(db_session, a.id) == {"event.received": 1, "event.redelivered": 1}
    assert audit_counts(db_session, b.id) == {"event.received": 1}


def test_merchant_cannot_see_or_modify_another_merchants_event(db_session):
    a, b = make_merchant(db_session), make_merchant(db_session)
    ra = ingest(db_session, a, payment_body(), event_id="evt_private_1")

    assert get_event_by_event_id(db_session, b.id, "evt_private_1") is None
    assert mark_event_failed(db_session, merchant_id=b.id, event_pk=ra.event_pk,
                             error=RuntimeError("x")) is False
    assert get_event_by_event_id(db_session, a.id, "evt_private_1").processing_status is RECEIVED
    assert audit_counts(db_session, b.id) == {}


def test_unknown_merchant_is_refused_and_nothing_is_stored(db_session):
    with pytest.raises(UnknownMerchantError):
        ingest_event(db_session, merchant_id=uuid.uuid4(), source=SIM, event_id="evt_ghost_1",
                     event_type="payment.captured", payload=payment_body())
    count = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event_id == "evt_ghost_1")
    )
    assert count == 0


# ------------------------------------------------------------- event ids


@pytest.mark.parametrize("bad", [None, "", "   ", "\t\n", "has space", "x" * 129, "evt/1", 12345])
def test_missing_or_malformed_event_id_is_rejected(db_session, bad):
    m = make_merchant(db_session)
    with pytest.raises(InvalidEventIdError):
        ingest_event(db_session, merchant_id=m.id, source=SIM, event_id=bad,
                     event_type="payment.captured", payload=payment_body())
    assert event_rows(db_session, m.id) == []
    assert audit_rows(db_session, m.id) == []


# ------------------------------------------------------------ signatures


@pytest.mark.parametrize("flag", [None, False, "yes", 1])
def test_razorpay_event_without_verified_signature_is_rejected(db_session, flag):
    m = make_merchant(db_session)
    with pytest.raises(SignatureNotVerifiedError):
        ingest(db_session, m, payment_body(), source=RZP, signature_verified=flag)
    assert event_rows(db_session, m.id) == []
    assert audit_rows(db_session, m.id) == []


def test_razorpay_event_with_verified_signature_is_accepted(db_session):
    m = make_merchant(db_session)
    result = ingest(db_session, m, payment_body(), event_id="evt_rzp_1",
                    source=RZP, signature_verified=True)
    assert result.outcome is IngestionOutcome.ACCEPTED
    row = get_event_by_event_id(db_session, m.id, "evt_rzp_1")
    assert row.source is RZP and row.signature_verified is True
    audit = audit_rows(db_session, m.id)[0]
    assert audit.actor_type is ActorType.WEBHOOK and audit.actor_id == "razorpay_webhook"


def test_simulated_event_is_accepted_without_signature(db_session):
    m = make_merchant(db_session)
    result = ingest(db_session, m, payment_body(), event_id="evt_sim_1", signature_verified=None)
    assert result.outcome is IngestionOutcome.ACCEPTED
    assert get_event_by_event_id(db_session, m.id, "evt_sim_1").signature_verified is None


def test_simulated_event_cannot_claim_a_verified_signature(db_session):
    m = make_merchant(db_session)
    with pytest.raises(IngestionError):
        ingest(db_session, m, payment_body(), signature_verified=True)
    assert event_rows(db_session, m.id) == []


# ------------------------------------------- invalid fields -> failed events


def _entity(body):
    return body["payload"]["payment"]["entity"]


INVALID_PAYMENT_CASES = [
    ("missing_order_id", lambda b: _entity(b).pop("order_id"), "missing payment.order_id"),
    ("missing_payment_id", lambda b: _entity(b).pop("id"), "missing payment.id"),
    ("bad_payment_id", lambda b: _entity(b).update(id="payment_123"), "invalid payment.id"),
    ("bad_order_id", lambda b: _entity(b).update(order_id="ord_1"), "invalid payment.order_id"),
    ("missing_amount", lambda b: _entity(b).pop("amount"), "missing payment.amount"),
    ("zero_amount", lambda b: _entity(b).update(amount=0), "invalid payment.amount"),
    ("negative_amount", lambda b: _entity(b).update(amount=-5), "invalid payment.amount"),
    ("float_amount", lambda b: _entity(b).update(amount=500.5), "invalid payment.amount"),
    ("string_amount", lambda b: _entity(b).update(amount="50000"), "invalid payment.amount"),
    ("bool_amount", lambda b: _entity(b).update(amount=True), "invalid payment.amount"),
    ("huge_amount", lambda b: _entity(b).update(amount=10**13), "invalid payment.amount"),
    ("missing_currency", lambda b: _entity(b).pop("currency"), "missing payment.currency"),
    ("foreign_currency", lambda b: _entity(b).update(currency="USD"), "unsupported payment.currency"),
    ("garbage_currency", lambda b: _entity(b).update(currency="rupees"), "invalid payment.currency"),
    ("missing_status", lambda b: _entity(b).pop("status"), "missing payment.status"),
    ("status_contradicts_event", lambda b: _entity(b).update(status="failed"), "invalid payment.status"),
    ("missing_timestamp", lambda b: b.pop("created_at"), "missing created_at"),
    ("string_timestamp", lambda b: b.update(created_at="2026-01-01"), "invalid created_at"),
    ("far_future_timestamp", lambda b: b.update(created_at=ts() + 10 * 86400), "invalid created_at"),
    ("ancient_timestamp", lambda b: b.update(created_at=5), "invalid created_at"),
    ("missing_entity", lambda b: b.update(payload={}), "missing payload.payment.entity"),
    ("entity_not_object", lambda b: b["payload"]["payment"].update(entity="x"), "invalid payload.payment.entity"),
]


@pytest.mark.parametrize("label,mutate,reason", INVALID_PAYMENT_CASES,
                         ids=[c[0] for c in INVALID_PAYMENT_CASES])
def test_invalid_payment_fields_are_recorded_as_failed(db_session, label, mutate, reason):
    m = make_merchant(db_session)
    body = payment_body("payment.captured")
    mutate(body)
    result = ingest(db_session, m, body, event_id="evt_bad_1")

    assert result.outcome is IngestionOutcome.REJECTED
    assert result.needs_processing is False
    assert result.processing_status is FAILED
    assert result.reason == f"validation: {reason}"

    row = get_event_by_event_id(db_session, m.id, "evt_bad_1")
    assert row.processing_status is FAILED
    assert row.processing_error == f"validation: {reason}"
    assert row.processed_at is not None
    assert row.payload.get("validation_failed") is True
    assert "rahul" not in json.dumps(row.payload) and "9876543210" not in json.dumps(row.payload)
    assert audit_counts(db_session, m.id) == {"event.validation_failed": 1}


def test_failed_event_keeps_individually_valid_ids_for_searching(db_session):
    m = make_merchant(db_session)
    body = payment_body("payment.captured")
    _entity(body).pop("amount")
    ingest(db_session, m, body, event_id="evt_bad_ids_1")
    row = get_event_by_event_id(db_session, m.id, "evt_bad_ids_1")
    assert row.razorpay_payment_id == "pay_TEST1"
    assert row.razorpay_order_id == "order_TEST1"
    assert row.occurred_at.timestamp() == body["created_at"]


INVALID_ORDER_PAID_CASES = [
    ("missing_order_id", lambda b: b["payload"]["order"]["entity"].pop("id"), "missing order.id"),
    ("underpaid", lambda b: b["payload"]["order"]["entity"].update(amount_paid=40000), "inconsistent order.amount_paid"),
    ("not_paid_status", lambda b: b["payload"]["order"]["entity"].update(status="attempted"), "invalid order.status"),
    ("payment_for_other_order", lambda b: b["payload"]["payment"]["entity"].update(order_id="order_OTHER"),
     "payment.order_id does not match order.id"),
]


@pytest.mark.parametrize("label,mutate,reason", INVALID_ORDER_PAID_CASES,
                         ids=[c[0] for c in INVALID_ORDER_PAID_CASES])
def test_invalid_order_paid_events_are_recorded_as_failed(db_session, label, mutate, reason):
    m = make_merchant(db_session)
    body = order_paid_body()
    mutate(body)
    result = ingest(db_session, m, body)
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reason == f"validation: {reason}"


INVALID_REFUND_CASES = [
    ("missing_refund_id", lambda b: b["payload"]["refund"]["entity"].pop("id"), "missing refund.id"),
    ("bad_refund_id", lambda b: b["payload"]["refund"]["entity"].update(id="ref_1"), "invalid refund.id"),
    ("missing_payment_id", lambda b: b["payload"]["refund"]["entity"].pop("payment_id"), "missing refund.payment_id"),
    ("missing_amount", lambda b: b["payload"]["refund"]["entity"].pop("amount"), "missing refund.amount"),
    ("zero_amount", lambda b: b["payload"]["refund"]["entity"].update(amount=0), "invalid refund.amount"),
    ("float_amount", lambda b: b["payload"]["refund"]["entity"].update(amount=99.5), "invalid refund.amount"),
    ("pending_refund", lambda b: b["payload"]["refund"]["entity"].update(status="pending"), "invalid refund.status"),
    ("payment_mismatch", lambda b: b["payload"]["payment"]["entity"].update(id="pay_OTHER"),
     "payment.id does not match refund.payment_id"),
]


@pytest.mark.parametrize("label,mutate,reason", INVALID_REFUND_CASES,
                         ids=[c[0] for c in INVALID_REFUND_CASES])
def test_invalid_refund_events_are_recorded_as_failed(db_session, label, mutate, reason):
    m = make_merchant(db_session)
    body = refund_body()
    mutate(body)
    result = ingest(db_session, m, body)
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reason == f"validation: {reason}"


@pytest.mark.parametrize(
    "payload,reason",
    [
        (["not", "an", "object"], "payload must be an object"),
        (None, "payload must be an object"),
        ({"x": {1, 2}}, "payload is not valid JSON data"),
        ({"blob": "x" * (MAX_RAW_PAYLOAD_BYTES + 1)}, "payload too large"),
    ],
    ids=["list", "none", "not_json", "too_large"],
)
def test_unusable_payloads_are_recorded_as_failed(db_session, payload, reason):
    m = make_merchant(db_session)
    result = ingest_event(db_session, merchant_id=m.id, source=SIM, event_id=eid(),
                          event_type="payment.captured", payload=payload)
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reason == f"validation: {reason}"


def test_missing_event_type_is_recorded_as_failed(db_session):
    m = make_merchant(db_session)
    result = ingest_event(db_session, merchant_id=m.id, source=SIM, event_id="evt_notype_1",
                          event_type=None, payload={"payload": {}})
    assert result.outcome is IngestionOutcome.REJECTED
    assert result.reason == "validation: missing event_type"
    assert get_event_by_event_id(db_session, m.id, "evt_notype_1").event_type == "unknown"


def test_malformed_event_type_is_recorded_as_failed(db_session):
    m = make_merchant(db_session)
    result = ingest_event(db_session, merchant_id=m.id, source=SIM, event_id="evt_badtype_1",
                          event_type="pay ment!", payload={})
    assert result.reason == "validation: invalid event_type"
    assert get_event_by_event_id(db_session, m.id, "evt_badtype_1").event_type == "invalid"


# ------------------------------------------------------------ unknown types


def test_unknown_event_type_is_stored_as_ignored_without_the_raw_body(db_session):
    m = make_merchant(db_session)
    body = {"event": "payment.dispute.created", "created_at": ts(),
            "payload": {"payment": {"entity": {"email": "secret.person@example.com"}}}}
    result = ingest(db_session, m, body, event_id="evt_unknown_1")

    assert result.outcome is IngestionOutcome.IGNORED
    assert result.needs_processing is False
    assert result.processing_status is IGNORED

    row = get_event_by_event_id(db_session, m.id, "evt_unknown_1")
    assert row.processing_status is IGNORED
    assert row.processed_at is not None
    assert row.payload == {"schema": 1, "event_type": "payment.dispute.created",
                           "note": "unsupported_event_type"}
    assert audit_counts(db_session, m.id) == {"event.ignored_unsupported": 1}


# ---------------------------------------------- rollback and retry behavior


def test_failed_downstream_work_keeps_the_event_and_allows_retry(db_session):
    m = make_merchant(db_session)
    body = payment_body()
    first = ingest(db_session, m, body, event_id="evt_retry_1")

    # Downstream work fails inside its own savepoint and is rolled back.
    caught = None
    try:
        with db_session.begin_nested():
            db_session.execute(
                update(PaymentEvent)
                .where(PaymentEvent.merchant_id == m.id, PaymentEvent.id == first.event_pk)
                .values(processing_status=PROCESSED)
                .execution_options(synchronize_session=False)
            )
            raise RuntimeError("downstream exploded for rahul@example.com")
    except RuntimeError as exc:
        caught = exc
    assert caught is not None
    assert get_event_by_event_id(db_session, m.id, "evt_retry_1").processing_status is RECEIVED

    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=first.event_pk,
                             error=caught) is True
    row = get_event_by_event_id(db_session, m.id, "evt_retry_1")
    assert row.processing_status is FAILED
    assert row.processing_error == "processing: RuntimeError"

    redelivery = ingest(db_session, m, body, event_id="evt_retry_1")
    assert redelivery.outcome is IngestionOutcome.DUPLICATE
    assert redelivery.processing_status is FAILED
    assert redelivery.needs_processing is True
    assert redelivery.delivery_count == 2

    set_status(db_session, m.id, first.event_pk, PROCESSED)
    final = ingest(db_session, m, body, event_id="evt_retry_1")
    assert final.needs_processing is False and final.delivery_count == 3
    assert len(event_rows(db_session, m.id)) == 1
    assert audit_counts(db_session, m.id) == {
        "event.received": 1, "event.processing_failed": 1,
        "event.redelivered": 1, "event.duplicate_ignored": 1,
    }


def test_mark_event_failed_leaves_processed_and_validation_failed_events_alone(db_session):
    m = make_merchant(db_session)
    done = ingest(db_session, m, payment_body(), event_id="evt_keep_1")
    set_status(db_session, m.id, done.event_pk, PROCESSED)
    bad_body = payment_body()
    _entity(bad_body).pop("amount")
    bad = ingest(db_session, m, bad_body, event_id="evt_keep_2")

    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=done.event_pk,
                             error=RuntimeError("x")) is False
    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=bad.event_pk,
                             error=RuntimeError("x")) is False
    assert get_event_by_event_id(db_session, m.id, "evt_keep_1").processing_status is PROCESSED
    assert get_event_by_event_id(db_session, m.id, "evt_keep_2").processing_error == "validation: missing payment.amount"


# ------------------------- mark_event_failed: no exception messages stored

SENSITIVE_MESSAGES = [
    "failed for rahul@example.com",
    "contact +919876543210 could not be charged",
    "token=eyJhbGciOiJIUzI1NiJ9.abc.def rejected",
    "Bearer sk-ant-api03-SECRETSECRET was refused",
    "card 4111111111111111 declined, VPA rahul.sharma@okhdfc",
]


def _stored_error_and_audit_error(db, merchant_id, event_id):
    row = get_event_by_event_id(db, merchant_id, event_id)
    audit = next(a for a in audit_rows(db, merchant_id) if a.action == "event.processing_failed")
    return row.processing_error, audit.details["error"]


@pytest.mark.parametrize("message", SENSITIVE_MESSAGES)
def test_exception_messages_are_never_stored(db_session, message):
    m = make_merchant(db_session)
    first = ingest(db_session, m, payment_body(), event_id="evt_nomsg_1")

    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=first.event_pk,
                             error=RuntimeError(message)) is True

    stored, audited = _stored_error_and_audit_error(db_session, m.id, "evt_nomsg_1")
    assert stored == "processing: RuntimeError"
    assert audited == "processing: RuntimeError"
    for fragment in ("rahul", "9876543210", "eyJ", "sk-ant", "SECRET", "4111", "okhdfc", "@"):
        assert fragment not in stored
        assert fragment not in json.dumps(audited)


def test_exception_class_is_accepted_as_well_as_an_instance(db_session):
    m = make_merchant(db_session)
    first = ingest(db_session, m, payment_body(), event_id="evt_cls_1")
    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=first.event_pk,
                             error=ValueError) is True
    assert get_event_by_event_id(db_session, m.id, "evt_cls_1").processing_error == "processing: ValueError"


def test_builtin_exception_name_string_is_accepted(db_session):
    m = make_merchant(db_session)
    first = ingest(db_session, m, payment_body(), event_id="evt_name_1")
    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=first.event_pk,
                             error="TimeoutError") is True
    assert get_event_by_event_id(db_session, m.id, "evt_name_1").processing_error == "processing: TimeoutError"


@pytest.mark.parametrize(
    "unsafe",
    [
        "RuntimeError: failed for rahul@example.com",   # message smuggled into a string
        "rahul@example.com",
        "+919876543210",
        "token=abc123",
        "boom",                                          # free text, not a built-in exception name
        "",
        "   ",
        None,
        42,
        object(),
    ],
)
def test_unsafe_or_missing_error_value_becomes_unknown_error(db_session, unsafe):
    m = make_merchant(db_session)
    first = ingest(db_session, m, payment_body(), event_id="evt_unknown_err_1")
    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=first.event_pk,
                             error=unsafe) is True
    stored, audited = _stored_error_and_audit_error(db_session, m.id, "evt_unknown_err_1")
    assert stored == "processing: unknown error"
    assert audited == "processing: unknown error"


def test_exception_class_with_an_unsafe_name_becomes_unknown_error(db_session):
    m = make_merchant(db_session)
    first = ingest(db_session, m, payment_body(), event_id="evt_badcls_1")
    weird = type("leak rahul@example.com", (Exception,), {})
    assert mark_event_failed(db_session, merchant_id=m.id, event_pk=first.event_pk,
                             error=weird("anything")) is True
    stored, audited = _stored_error_and_audit_error(db_session, m.id, "evt_badcls_1")
    assert stored == "processing: unknown error"
    assert "rahul" not in stored and "rahul" not in audited


def test_audit_failure_rolls_back_the_whole_intake_and_a_retry_succeeds(db_session, monkeypatch):
    m = make_merchant(db_session)
    body = payment_body()

    def broken_audit(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(ingestion, "log_audit", broken_audit)
    with pytest.raises(RuntimeError):
        ingest(db_session, m, body, event_id="evt_atomic_1")
    assert get_event_by_event_id(db_session, m.id, "evt_atomic_1") is None  # no half-written event

    monkeypatch.undo()
    retry = ingest(db_session, m, body, event_id="evt_atomic_1")
    assert retry.outcome is IngestionOutcome.ACCEPTED and retry.delivery_count == 1
    assert audit_counts(db_session, m.id) == {"event.received": 1}


# ===================== real PostgreSQL: separate connections, real commits ====
# These touch ONLY the recovery_brain_test database. The fixture below asserts
# the engine URL and SELECT current_database() before creating any row.


@pytest.fixture()
def committed_merchant(test_engine):
    assert test_engine.url.database == TEST_DB_NAME
    assert test_engine.url.database != dev_engine.url.database
    with Session(test_engine) as probe:
        assert probe.scalar(text("SELECT current_database()")) == TEST_DB_NAME

    with Session(test_engine, expire_on_commit=False) as s:
        merchant = Merchant(business_name="Concurrency Test",
                            email=f"conc-{uuid.uuid4().hex[:10]}@test-demo.in",
                            password_hash="x")
        s.add(merchant)
        s.commit()
        merchant_id = merchant.id
    try:
        yield merchant_id
    finally:
        with Session(test_engine) as s:
            assert s.scalar(text("SELECT current_database()")) == TEST_DB_NAME
            s.execute(delete(Merchant).where(Merchant.id == merchant_id))  # DB cascades
            s.commit()
        with Session(test_engine) as s:
            left = s.scalar(select(func.count()).select_from(PaymentEvent)
                            .where(PaymentEvent.merchant_id == merchant_id))
            assert left == 0, "test left committed events behind"


def _deliver(engine, merchant_id, event_id, body, barrier=None):
    with Session(engine, expire_on_commit=False, autoflush=False) as s:
        s.execute(text("SET LOCAL lock_timeout = '10s'"))  # a bug fails instead of hanging
        if barrier is not None:
            barrier.wait(timeout=15)
        return ingest_event(s, merchant_id=merchant_id, source=SIM, event_id=event_id,
                            event_type=body["event"], payload=body)


def test_concurrent_duplicate_delivery_is_recorded_once_real_postgres(test_engine, committed_merchant):
    n = 8
    barrier = threading.Barrier(n)
    body = payment_body("payment.captured")
    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(_deliver, test_engine, committed_merchant, "evt_race_1", body, barrier)
                   for _ in range(n)]
        results = [f.result(timeout=60) for f in futures]

    assert Counter(r.outcome for r in results) == {
        IngestionOutcome.ACCEPTED: 1, IngestionOutcome.DUPLICATE: n - 1,
    }
    assert len({r.event_pk for r in results}) == 1

    with Session(test_engine) as s:
        rows = event_rows(s, committed_merchant)
        assert len(rows) == 1
        assert rows[0].delivery_count == n
        assert rows[0].processing_status is RECEIVED
        assert audit_counts(s, committed_merchant) == {
            "event.received": 1, "event.redelivered": n - 1,
        }


def test_second_delivery_waits_for_an_uncommitted_event_then_reports_duplicate(test_engine, committed_merchant):
    body = payment_body("payment.captured")
    holder = Session(test_engine, expire_on_commit=False)
    try:
        # Session A has inserted a finished (processed) event but not yet committed.
        holder.add(PaymentEvent(
            merchant_id=committed_merchant, source=SIM, event_id="evt_block_1",
            event_type="payment.captured", processing_status=PROCESSED,
            payload={"schema": 1},
        ))
        holder.flush()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_deliver, test_engine, committed_merchant, "evt_block_1", body)
            time.sleep(0.7)
            assert not future.done(), "the second delivery should be blocked by the unique index"
            holder.commit()
            result = future.result(timeout=30)
    finally:
        holder.close()

    assert result.outcome is IngestionOutcome.DUPLICATE
    assert result.processing_status is PROCESSED
    assert result.needs_processing is False
    assert result.delivery_count == 2
    with Session(test_engine) as s:
        assert len(event_rows(s, committed_merchant)) == 1


def test_downstream_rollback_cannot_erase_a_received_event_real_postgres(test_engine, committed_merchant):
    body = payment_body("payment.captured")
    with Session(test_engine, expire_on_commit=False) as s:
        first = ingest_event(s, merchant_id=committed_merchant, source=SIM, event_id="evt_durable_1",
                             event_type="payment.captured", payload=body)

    # Downstream work in a separate transaction fails and rolls back.
    with Session(test_engine) as work:
        work.execute(
            update(PaymentEvent)
            .where(PaymentEvent.merchant_id == committed_merchant, PaymentEvent.id == first.event_pk)
            .values(processing_status=PROCESSED)
        )
        work.rollback()

    with Session(test_engine) as check:
        row = get_event_by_event_id(check, committed_merchant, "evt_durable_1")
        assert row is not None and row.processing_status is RECEIVED
        assert mark_event_failed(check, merchant_id=committed_merchant,
                                 event_pk=first.event_pk, error=RuntimeError("boom")) is True

    with Session(test_engine, expire_on_commit=False) as s:
        retry = ingest_event(s, merchant_id=committed_merchant, source=SIM, event_id="evt_durable_1",
                             event_type="payment.captured", payload=body)
    assert retry.outcome is IngestionOutcome.DUPLICATE
    assert retry.needs_processing is True
    assert retry.delivery_count == 2
    assert retry.processing_status is FAILED


def test_mislabelled_event_is_durable_and_final_real_postgres(test_engine, committed_merchant):
    liar = payment_body("payment.failed")
    with Session(test_engine, expire_on_commit=False) as s:
        result = ingest_event(s, merchant_id=committed_merchant, source=SIM, event_id="evt_liar_1",
                              event_type="payment.captured", payload=liar)
    assert result.outcome is IngestionOutcome.REJECTED
    with Session(test_engine) as check:
        row = get_event_by_event_id(check, committed_merchant, "evt_liar_1")
        assert row.processing_status is FAILED and row.event_type == "invalid"
        assert mark_event_failed(check, merchant_id=committed_merchant,
                                 event_pk=row.id, error=RuntimeError("x")) is False

# ---------------------------------------------------------------------------
# Payment state integration tests
# ---------------------------------------------------------------------------

from app.services.payment_state import ApplyOutcome
from app.services.payment_state_part2 import apply_event


def _store_and_apply_payment_event(db, merchant, body):
    event_id = eid()
    ingest(db, merchant, body, event_id=event_id, source=SIM)
    event = get_event_by_event_id(db, merchant.id, event_id)
    assert event is not None
    outcome = apply_event(db, merchant.id, event.id)
    return event, outcome


def test_payment_state_order_paid_then_capture(db_session):
    merchant = make_merchant(db_session)

    _, order_outcome = _store_and_apply_payment_event(
        db_session, merchant, order_paid_body()
    )
    assert order_outcome in (ApplyOutcome.APPLIED, ApplyOutcome.NOOP)

    event, outcome = _store_and_apply_payment_event(
        db_session, merchant, payment_body("payment.captured")
    )
    assert outcome in (ApplyOutcome.APPLIED, ApplyOutcome.NOOP)
    assert event.payment_id is not None


def test_payment_state_processed_event_cannot_be_applied_twice(db_session):
    merchant = make_merchant(db_session)

    _store_and_apply_payment_event(
        db_session, merchant, order_paid_body()
    )
    event, first_outcome = _store_and_apply_payment_event(
        db_session, merchant, payment_body("payment.captured")
    )

    assert first_outcome in (ApplyOutcome.APPLIED, ApplyOutcome.NOOP)
    assert apply_event(db_session, merchant.id, event.id) == ApplyOutcome.ALREADY_FINAL


def test_payment_state_refund_after_capture(db_session):
    merchant = make_merchant(db_session)

    _store_and_apply_payment_event(
        db_session, merchant, order_paid_body()
    )
    _store_and_apply_payment_event(
        db_session, merchant, payment_body("payment.captured")
    )

    event, outcome = _store_and_apply_payment_event(
        db_session, merchant, refund_body()
    )

    assert outcome in (
        ApplyOutcome.APPLIED,
        ApplyOutcome.NOOP,
        ApplyOutcome.DUPLICATE_REFUND_IGNORED,
    )
    assert event.payment_id is not None


def test_payment_authorized_then_captured_uses_same_payment(db_session):
    merchant = make_merchant(db_session)

    _store_and_apply_payment_event(
        db_session, merchant, order_paid_body()
    )

    authorized_event, authorized_outcome = _store_and_apply_payment_event(
        db_session, merchant, payment_body("payment.authorized")
    )
    captured_event, captured_outcome = _store_and_apply_payment_event(
        db_session, merchant, payment_body("payment.captured")
    )

    assert authorized_outcome in (ApplyOutcome.APPLIED, ApplyOutcome.NOOP)
    assert captured_outcome in (ApplyOutcome.APPLIED, ApplyOutcome.NOOP)
    assert authorized_event.payment_id is not None
    assert captured_event.payment_id == authorized_event.payment_id


def test_duplicate_refund_notification_is_ignored(db_session):
    merchant = make_merchant(db_session)

    _store_and_apply_payment_event(
        db_session, merchant, order_paid_body()
    )
    _store_and_apply_payment_event(
        db_session, merchant, payment_body("payment.captured")
    )

    _, first_outcome = _store_and_apply_payment_event(
        db_session, merchant, refund_body()
    )
    _, second_outcome = _store_and_apply_payment_event(
        db_session, merchant, refund_body()
    )

    assert first_outcome == ApplyOutcome.APPLIED
    assert second_outcome == ApplyOutcome.DUPLICATE_REFUND_IGNORED
