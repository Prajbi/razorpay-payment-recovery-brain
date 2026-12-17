import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.models.base import DataSource
from app.models.event import EventProcessingStatus
from app.models.order import GatewayOrderStatus
from app.models.payment import PaymentStatus
from app.services import payment_state as ps
from app.services.payment_state import (
    REVIEW_PROVISIONAL_ALREADY_PAID,
    ApplyOutcome,
    DataMismatchError,
    OrderPaidAction,
    OrderSnapshot,
    PaymentNotCapturedError,
    PaymentSnapshot,
    RefundAction,
    RefundConflictError,
    RefundEventRecord,
    RefundExceedsPaymentError,
    SourceMismatchError,
    decide_payment_transition,
    payment_state_clock,
    plan_order_paid,
    plan_order_update,
    plan_refund,
)

BASE = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
P = PaymentStatus
G = GatewayOrderStatus
E = EventProcessingStatus
SIM = DataSource.SIMULATION
RZP = DataSource.RAZORPAY


def t(seconds: int | None):
    return None if seconds is None else BASE + timedelta(seconds=seconds)


# ------------------------------------------------------------------- clock


def test_clock_is_latest_nonnull_timestamp():
    assert payment_state_clock(t(10), t(30), t(20)) == t(30)
    assert payment_state_clock(None, None, t(5)) == t(5)


def test_clock_none_when_no_timestamps():
    assert payment_state_clock(None, None, None) is None


# -------------------------------------------------------- transition table

A, C, F, N = P.AUTHORIZED, P.CAPTURED, P.FAILED, None
OK, ST, NO = ApplyOutcome.APPLIED, ApplyOutcome.STALE, ApplyOutcome.NOOP

TRANSITIONS = [
    # label, current, a_at, c_at, f_at, incoming, when, outcome, status, updates, ooo
    ("no_row_captured", N, N, N, N, C, 10, OK, C, {"captured_at": 10}, False),
    ("no_row_failed", N, N, N, N, F, 10, OK, F, {"failed_at": 10}, False),
    ("created_authorized", P.CREATED, N, N, N, A, 10, OK, A, {"authorized_at": 10}, False),
    ("auth_to_captured", A, 10, N, N, C, 20, OK, C, {"captured_at": 20}, False),
    ("auth_to_failed_newer", A, 10, N, N, F, 20, OK, F, {"failed_at": 20}, False),
    ("auth_failed_older_is_stale", A, 10, N, N, F, 5, ST, A, {"failed_at": 5}, True),
    ("auth_failed_tie_is_stale", A, 10, N, N, F, 10, ST, A, {"failed_at": 10}, True),
    ("auth_auth_same_noop", A, 10, N, N, A, 10, NO, A, {}, False),
    ("auth_auth_older_noop_no_overwrite", A, 10, N, N, A, 5, NO, A, {}, False),
    ("auth_auth_backfills_null", A, N, N, N, A, 7, NO, A, {"authorized_at": 7}, False),
    ("failed_to_auth_newer", F, N, N, 10, A, 20, OK, A, {"authorized_at": 20}, False),
    ("failed_to_auth_tie_applies", F, N, N, 10, A, 10, OK, A, {"authorized_at": 10}, False),
    ("failed_auth_older_is_stale", F, N, N, 10, A, 5, ST, F, {"authorized_at": 5}, True),
    ("failed_to_captured_newer", F, N, N, 10, C, 20, OK, C, {"captured_at": 20}, False),
    ("failed_to_captured_older_D1", F, N, N, 10, C, 5, OK, C, {"captured_at": 5}, True),
    ("failed_failed_noop_keeps_time", F, N, N, 10, F, 20, NO, F, {}, False),
    ("failed_failed_backfills_null", F, N, N, N, F, 20, NO, F, {"failed_at": 20}, False),
    ("reauth_updates_to_later_time", F, 5, N, 10, A, 20, OK, A, {"authorized_at": 20}, False),
    ("captured_captured_noop", C, N, 20, N, C, 30, NO, C, {}, False),
    ("captured_captured_backfills", C, N, N, N, C, 30, NO, C, {"captured_at": 30}, False),
    ("captured_not_downgraded_by_auth", C, 10, 20, N, A, 5, ST, C, {}, True),
    ("captured_auth_backfills_null", C, N, 20, N, A, 5, ST, C, {"authorized_at": 5}, True),
    ("captured_not_downgraded_by_failed", C, 10, 20, 10, F, 30, ST, C, {}, True),
    ("refunded_ignores_capture", P.REFUNDED, 10, 20, N, C, 30, ST, P.REFUNDED, {}, True),
    ("refunded_ignores_auth", P.REFUNDED, N, 20, N, A, 30, ST, P.REFUNDED, {"authorized_at": 30}, True),
    ("refunded_ignores_failed", P.REFUNDED, 10, 20, 5, F, 40, ST, P.REFUNDED, {}, True),
]


@pytest.mark.parametrize(
    "label,current,a_at,c_at,f_at,incoming,when,outcome,status,updates,ooo",
    TRANSITIONS,
    ids=[row[0] for row in TRANSITIONS],
)
def test_transition_table(label, current, a_at, c_at, f_at, incoming, when,
                          outcome, status, updates, ooo):
    decision = decide_payment_transition(
        current,
        authorized_at=t(a_at),
        captured_at=t(c_at),
        failed_at=t(f_at),
        incoming=incoming,
        event_time=t(when),
    )
    assert decision.outcome is outcome
    assert decision.new_status is status
    assert decision.timestamp_updates == {k: t(v) for k, v in updates.items()}
    assert decision.out_of_order is ooo


def test_captured_is_never_downgraded_by_any_older_or_newer_event():
    for incoming in (A, F):
        for when in (1, 100, 10_000):
            d = decide_payment_transition(
                C, authorized_at=t(10), captured_at=t(20), failed_at=t(15),
                incoming=incoming, event_time=t(when),
            )
            assert d.new_status is C and d.outcome is ST


def test_failed_is_never_final():
    d = decide_payment_transition(
        F, authorized_at=None, captured_at=None, failed_at=t(10),
        incoming=C, event_time=t(2),
    )
    assert d.new_status is C and d.outcome is OK


def test_failure_history_is_never_cleared_on_recovery():
    d = decide_payment_transition(
        F, authorized_at=None, captured_at=None, failed_at=t(10),
        incoming=C, event_time=t(20),
    )
    assert "failed_at" not in d.timestamp_updates  # nothing clears or rewrites it
    assert set(d.timestamp_updates) == {"captured_at"}


@pytest.mark.parametrize("bad", [P.CREATED, P.REFUNDED])
def test_only_authorized_captured_failed_are_valid_incoming(bad):
    with pytest.raises(ValueError):
        decide_payment_transition(
            None, authorized_at=None, captured_at=None, failed_at=None,
            incoming=bad, event_time=t(1),
        )


# ----------------------------------------------------------------- refunds


def rec(refund_id, amount, *, pay="pay_1", status=E.PROCESSED):
    return RefundEventRecord(uuid.uuid4(), refund_id, pay, amount, status)


def refund(related=(), *, rid="rfnd_N", amount=1000, total=10000, status=P.CAPTURED, pay="pay_1"):
    return plan_refund(
        razorpay_payment_id=pay, payment_amount_paise=total, payment_status=status,
        refund_id=rid, refund_amount_paise=amount, related_events=list(related),
    )


def test_partial_refund_stays_captured():
    plan = refund(amount=2500)
    assert plan.action is RefundAction.APPLY
    assert plan.refund_total_paise == 2500 and plan.new_status is P.CAPTURED


def test_two_partial_refunds_sum():
    plan = refund([rec("rfnd_A", 2500)], amount=3000)
    assert plan.refund_total_paise == 5500 and plan.new_status is P.CAPTURED


def test_partials_reaching_full_amount_become_refunded():
    plan = refund([rec("rfnd_A", 6000)], amount=4000)
    assert plan.refund_total_paise == 10000 and plan.new_status is P.REFUNDED


def test_single_full_refund_becomes_refunded():
    assert refund(amount=10000).new_status is P.REFUNDED


def test_totals_use_distinct_refund_ids_only():
    plan = refund([rec("rfnd_A", 3000), rec("rfnd_A", 3000)], amount=1000)
    assert plan.refund_total_paise == 4000


def test_same_other_refund_id_with_two_amounts_conflicts():
    with pytest.raises(RefundConflictError):
        refund([rec("rfnd_A", 3000), rec("rfnd_A", 4000)], amount=1000)


def test_only_processed_refunds_of_this_payment_are_summed():
    related = [
        rec("rfnd_B", 9000, pay="pay_other"),
        rec("rfnd_C", 9000, status=E.RECEIVED),
        rec("rfnd_D", 9000, status=E.FAILED),
        rec("rfnd_E", 9000, status=E.IGNORED),
    ]
    assert refund(related, amount=1000).refund_total_paise == 1000


def test_same_refund_id_already_processed_is_a_duplicate():
    plan = refund([rec("rfnd_N", 1000)], amount=1000)
    assert plan.action is RefundAction.DUPLICATE
    assert plan.refund_total_paise is None and plan.new_status is None


@pytest.mark.parametrize("status", [E.PROCESSED, E.RECEIVED, E.FAILED, E.IGNORED])
def test_same_refund_id_with_different_amount_is_never_ignored(status):
    with pytest.raises(RefundConflictError):
        refund([rec("rfnd_N", 999, status=status)], amount=1000)


@pytest.mark.parametrize("status", [E.PROCESSED, E.RECEIVED, E.FAILED, E.IGNORED])
def test_same_refund_id_on_a_different_payment_is_never_ignored(status):
    with pytest.raises(DataMismatchError):
        refund([rec("rfnd_N", 1000, pay="pay_other", status=status)], amount=1000)


def test_conflict_wins_over_duplicate():
    related = [rec("rfnd_N", 1000), rec("rfnd_N", 777, status=E.RECEIVED)]
    with pytest.raises(RefundConflictError):
        refund(related, amount=1000)


def test_pending_identical_refund_does_not_make_this_a_duplicate():
    for status in (E.RECEIVED, E.FAILED, E.IGNORED):
        plan = refund([rec("rfnd_N", 1000, status=status)], amount=1000)
        assert plan.action is RefundAction.APPLY
        assert plan.refund_total_paise == 1000


@pytest.mark.parametrize("status", [P.CREATED, P.AUTHORIZED, P.FAILED])
def test_refund_before_capture_is_retryable(status):
    with pytest.raises(PaymentNotCapturedError) as info:
        refund(status=status)
    assert isinstance(info.value, ps.RetryablePaymentStateError)
    assert type(info.value).__name__ in ps.RETRYABLE_ERROR_NAMES


def test_conflict_is_checked_before_payment_status():
    with pytest.raises(RefundConflictError):
        refund([rec("rfnd_N", 5)], amount=1000, status=P.AUTHORIZED)


def test_over_refund_is_rejected():
    with pytest.raises(RefundExceedsPaymentError):
        refund([rec("rfnd_A", 9500)], amount=1000)


def test_new_refund_id_on_fully_refunded_payment_is_rejected():
    with pytest.raises(RefundExceedsPaymentError):
        refund([rec("rfnd_A", 10000)], amount=1, status=P.REFUNDED)


def test_replayed_refund_on_refunded_payment_is_a_duplicate_not_an_error():
    plan = refund([rec("rfnd_N", 10000)], amount=10000, status=P.REFUNDED)
    assert plan.action is RefundAction.DUPLICATE


@pytest.mark.parametrize("bad", [0, -5, 10.5, True, "100"])
def test_refund_amount_must_be_a_positive_integer(bad):
    with pytest.raises(ValueError):
        refund(amount=bad)


# ------------------------------------------------------------ order update


def order(**kw):
    base = dict(amount_paise=10000, amount_paid_paise=0, gateway_status=G.CREATED,
                is_provisional=False, paid_at=None, currency="INR", source=SIM)
    base.update(kw)
    return OrderSnapshot(**base)


def pay(status, amount=10000):
    return PaymentSnapshot(status, amount)


def test_no_payments_changes_nothing():
    u = plan_order_update(order(), [], trigger_time=t(10))
    assert (u.amount_paid_paise, u.gateway_status, u.paid_at) == (0, G.CREATED, None)
    assert u.needs_review is False and u.review_reason is None


def test_any_payment_moves_created_to_attempted():
    u = plan_order_update(order(), [pay(P.CREATED)], trigger_time=t(10))
    assert u.gateway_status is G.ATTEMPTED and u.amount_paid_paise == 0


def test_failed_payment_does_not_count_as_paid():
    u = plan_order_update(order(), [pay(P.FAILED)], trigger_time=t(10))
    assert u.amount_paid_paise == 0 and u.gateway_status is G.ATTEMPTED


def test_partial_capture_is_attempted_not_paid():
    u = plan_order_update(order(), [pay(P.CAPTURED, 4000)], trigger_time=t(10))
    assert u.amount_paid_paise == 4000 and u.gateway_status is G.ATTEMPTED


def test_full_capture_on_trusted_order_is_paid_with_paid_at():
    u = plan_order_update(order(), [pay(P.CAPTURED)], trigger_time=t(10))
    assert u.gateway_status is G.PAID and u.paid_at == t(10) and u.amount_paid_paise == 10000
    assert u.needs_review is False


def test_provisional_order_is_capped_at_attempted():
    u = plan_order_update(order(is_provisional=True), [pay(P.CAPTURED)], trigger_time=t(10))
    assert u.gateway_status is G.ATTEMPTED and u.paid_at is None
    assert u.amount_paid_paise == 10000  # money is still recorded
    assert u.needs_review is False


def test_replay_is_idempotent():
    payments = [pay(P.CAPTURED)]
    first = plan_order_update(order(), payments, trigger_time=t(10))
    replayed = plan_order_update(
        order(amount_paid_paise=first.amount_paid_paise, gateway_status=first.gateway_status,
              paid_at=first.paid_at),
        payments, trigger_time=t(99),
    )
    assert replayed == first


def test_amount_paid_never_lowers():
    u = plan_order_update(order(amount_paid_paise=10000), [pay(P.CAPTURED, 4000)], trigger_time=t(10))
    assert u.amount_paid_paise == 10000


def test_gateway_status_never_regresses():
    u = plan_order_update(
        order(gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=10000), [], trigger_time=t(10)
    )
    assert u.gateway_status is G.PAID and u.paid_at == t(5)


def test_paid_at_is_set_once():
    u = plan_order_update(
        order(gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=10000),
        [pay(P.CAPTURED)], trigger_time=t(99),
    )
    assert u.paid_at == t(5)


def test_duplicate_captures_give_gross_above_order_amount():
    u = plan_order_update(order(), [pay(P.CAPTURED), pay(P.CAPTURED)], trigger_time=t(10))
    assert u.amount_paid_paise == 20000 and u.gateway_status is G.PAID


def test_refunded_payment_still_counts_gross():
    u = plan_order_update(order(), [pay(P.REFUNDED)], trigger_time=t(10))
    assert u.amount_paid_paise == 10000


def test_order_update_outputs_are_integers():
    u = plan_order_update(order(), [pay(P.CAPTURED)], trigger_time=t(10))
    assert type(u.amount_paid_paise) is int


# ---------------------- provisional invariant: never promoted to PAID here


@pytest.mark.parametrize("start", [G.CREATED, G.ATTEMPTED])
@pytest.mark.parametrize(
    "payments",
    [
        [],
        [pay(P.CREATED)],
        [pay(P.FAILED)],
        [pay(P.CAPTURED, 4000)],
        [pay(P.CAPTURED, 10000)],
        [pay(P.CAPTURED, 10000), pay(P.CAPTURED, 10000)],  # gross above order amount
        [pay(P.REFUNDED, 10000)],
    ],
    ids=["none", "created", "failed", "partial", "full", "double", "refunded"],
)
def test_provisional_order_is_never_promoted_to_paid(start, payments):
    u = plan_order_update(
        order(is_provisional=True, gateway_status=start), payments, trigger_time=t(10)
    )
    assert u.gateway_status is not G.PAID
    assert u.paid_at is None
    assert u.needs_review is False


def test_provisional_cap_keeps_attempted_even_when_gross_equals_placeholder():
    u = plan_order_update(
        order(is_provisional=True, amount_paise=10000, gateway_status=G.ATTEMPTED),
        [pay(P.CAPTURED, 10000)], trigger_time=t(10),
    )
    assert u.gateway_status is G.ATTEMPTED and u.paid_at is None
    assert u.amount_paid_paise == 10000


def test_provisional_order_already_paid_is_flagged_not_regressed():
    u = plan_order_update(
        order(is_provisional=True, gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=4000),
        [pay(P.CAPTURED, 4000)], trigger_time=t(99),
    )
    assert u.gateway_status is G.PAID          # never silently regressed
    assert u.paid_at == t(5)                    # stored value untouched
    assert u.needs_review is True
    assert u.review_reason == REVIEW_PROVISIONAL_ALREADY_PAID
    assert u.amount_paid_paise == 4000


def test_provisional_already_paid_does_not_fabricate_paid_at():
    u = plan_order_update(
        order(is_provisional=True, gateway_status=G.PAID, paid_at=None),
        [pay(P.CAPTURED)], trigger_time=t(99),
    )
    assert u.gateway_status is G.PAID and u.paid_at is None
    assert u.needs_review is True


def test_provisional_already_paid_is_flagged_even_without_payments():
    u = plan_order_update(
        order(is_provisional=True, gateway_status=G.PAID, paid_at=t(5)),
        [], trigger_time=t(99),
    )
    assert u.needs_review is True and u.gateway_status is G.PAID


def test_provisional_already_paid_still_never_lowers_amount_paid():
    u = plan_order_update(
        order(is_provisional=True, gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=30000),
        [pay(P.CAPTURED, 4000)], trigger_time=t(99),
    )
    assert u.amount_paid_paise == 30000


def test_provisional_already_paid_flag_is_stable_on_replay():
    snap = order(is_provisional=True, gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=4000)
    first = plan_order_update(snap, [pay(P.CAPTURED, 4000)], trigger_time=t(10))
    second = plan_order_update(snap, [pay(P.CAPTURED, 4000)], trigger_time=t(20))
    assert first == second


def test_trusted_paid_order_is_not_flagged():
    u = plan_order_update(
        order(gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=10000),
        [pay(P.CAPTURED)], trigger_time=t(99),
    )
    assert u.needs_review is False and u.review_reason is None


# --------------------------------------------------------------- order.paid


def paid_plan(o, payments=(), *, amount=10000, paid=10000, source=SIM, currency="INR"):
    return plan_order_paid(
        o, list(payments), event_source=source, payload_amount_paise=amount,
        payload_paid_paise=paid, currency=currency, trigger_time=t(50),
    )


def test_order_paid_creates_a_missing_order_with_the_real_amount():
    plan = paid_plan(None, amount=25000, paid=25000)
    assert plan.action is OrderPaidAction.CREATE
    assert (plan.amount_paise, plan.amount_paid_paise) == (25000, 25000)
    assert plan.is_provisional is False and plan.gateway_status is G.PAID
    assert plan.paid_at == t(50)


def test_order_paid_corrects_a_provisional_order():
    o = order(is_provisional=True, amount_paise=4000, amount_paid_paise=4000,
              gateway_status=G.ATTEMPTED)
    plan = paid_plan(o, [pay(P.CAPTURED, 4000)], amount=10000, paid=10000)
    assert plan.action is OrderPaidAction.CORRECT_PROVISIONAL
    assert plan.amount_paise == 10000 and plan.previous_amount_paise == 4000
    assert plan.is_provisional is False and plan.gateway_status is G.PAID
    assert plan.amount_paid_paise == 10000 and plan.paid_at == t(50)


def test_provisional_correction_rejects_a_payment_larger_than_the_real_amount():
    o = order(is_provisional=True, amount_paise=20000)
    with pytest.raises(DataMismatchError):
        paid_plan(o, [pay(P.CAPTURED, 20000)], amount=10000, paid=10000)


def test_provisional_correction_rejects_source_and_currency_mismatch():
    o = order(is_provisional=True, source=RZP)
    with pytest.raises(SourceMismatchError):
        paid_plan(o, source=SIM)
    o2 = order(is_provisional=True, currency="INR")
    with pytest.raises(DataMismatchError):
        paid_plan(o2, currency="USD")


def test_trusted_order_amount_is_never_rewritten():
    with pytest.raises(DataMismatchError):
        paid_plan(order(amount_paise=10000), amount=12000, paid=12000)


def test_trusted_order_same_amount_advances_to_paid():
    plan = paid_plan(order(gateway_status=G.ATTEMPTED))
    assert plan.action is OrderPaidAction.ADVANCE
    assert plan.amount_paise == 10000 and plan.gateway_status is G.PAID
    assert plan.paid_at == t(50) and plan.previous_amount_paise is None


def test_order_paid_replay_on_a_paid_order_is_a_noop_and_keeps_paid_at():
    o = order(gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=10000)
    plan = paid_plan(o)
    assert plan.action is OrderPaidAction.NOOP and plan.paid_at == t(5)


def test_order_paid_never_lowers_amount_paid():
    o = order(gateway_status=G.ATTEMPTED, amount_paid_paise=30000)
    assert paid_plan(o, paid=10000).amount_paid_paise == 30000


def test_order_paid_counts_local_captured_gross():
    o = order(gateway_status=G.ATTEMPTED)
    plan = paid_plan(o, [pay(P.CAPTURED), pay(P.CAPTURED)], paid=10000)
    assert plan.amount_paid_paise == 20000


@pytest.mark.parametrize("amount,paid", [(0, 0), (-1, 5), (10000, 9999)])
def test_order_paid_rejects_inconsistent_payload_amounts(amount, paid):
    with pytest.raises(DataMismatchError):
        paid_plan(None, amount=amount, paid=paid)


def test_order_paid_source_mismatch_on_trusted_order():
    with pytest.raises(SourceMismatchError):
        paid_plan(order(source=RZP), source=SIM)


# ------------------------ order.paid: strict integer validation of amounts

NOT_STRICT_INTS = [True, False, 10000.0, 10000.5, "10000", None, b"10000", [10000]]
NOT_STRICT_IDS = ["true", "false", "float_whole", "float_frac", "str", "none", "bytes", "list"]


@pytest.mark.parametrize("bad", NOT_STRICT_INTS, ids=NOT_STRICT_IDS)
def test_order_paid_rejects_non_integer_amount(bad):
    with pytest.raises(DataMismatchError):
        paid_plan(None, amount=bad, paid=10000)


@pytest.mark.parametrize("bad", NOT_STRICT_INTS, ids=NOT_STRICT_IDS)
def test_order_paid_rejects_non_integer_paid(bad):
    with pytest.raises(DataMismatchError):
        paid_plan(None, amount=10000, paid=bad)


def test_order_paid_rejects_bool_in_both_fields():
    # True == 1, so (True, True) would otherwise look like a valid 1-paise order.
    with pytest.raises(DataMismatchError):
        paid_plan(None, amount=True, paid=True)


@pytest.mark.parametrize("amount,paid", [(0, 0), (-100, 0), (-100, 500)])
def test_order_paid_rejects_non_positive_amount(amount, paid):
    with pytest.raises(DataMismatchError):
        paid_plan(None, amount=amount, paid=paid)


def test_order_paid_rejects_paid_below_amount():
    with pytest.raises(DataMismatchError):
        paid_plan(None, amount=10000, paid=9999)


def test_order_paid_accepts_paid_equal_or_above_amount():
    assert paid_plan(None, amount=10000, paid=10000).amount_paid_paise == 10000
    assert paid_plan(None, amount=10000, paid=20000).amount_paid_paise == 20000


@pytest.mark.parametrize(
    "existing",
    [
        None,
        order(),
        order(is_provisional=True),
        order(gateway_status=G.PAID, paid_at=t(5), amount_paid_paise=10000),
    ],
    ids=["missing", "trusted", "provisional", "paid"],
)
def test_amount_validation_applies_before_any_order_state_is_consulted(existing):
    with pytest.raises(DataMismatchError):
        paid_plan(existing, amount=True, paid=10000)
    with pytest.raises(DataMismatchError):
        paid_plan(existing, amount=10000, paid="10000")


def test_invalid_amounts_fail_before_identity_checks():
    # A source mismatch AND a bad amount: the amount error wins, nothing else runs.
    with pytest.raises(DataMismatchError):
        paid_plan(order(source=RZP), source=SIM, amount=10.5, paid=10.5)


def test_valid_plan_amounts_are_plain_ints():
    plan = paid_plan(None, amount=10000, paid=10000)
    assert type(plan.amount_paise) is int and type(plan.amount_paid_paise) is int


# ------------------------------------------------------------ identity checks

PK1, PK2 = uuid.uuid4(), uuid.uuid4()


def identity(**kw):
    base = dict(stored_source=SIM, stored_amount_paise=5000, stored_currency="INR",
                stored_order_pk=PK1, incoming_source=SIM, incoming_amount_paise=5000,
                incoming_currency="INR", locked_order_pk=PK1)
    base.update(kw)
    ps.check_payment_identity(**base)


def test_matching_payment_identity_passes():
    identity()


@pytest.mark.parametrize(
    "override,error",
    [
        (dict(incoming_source=RZP), SourceMismatchError),
        (dict(locked_order_pk=PK2), DataMismatchError),
        (dict(incoming_amount_paise=5001), DataMismatchError),
        (dict(incoming_currency="USD"), DataMismatchError),
    ],
    ids=["source", "other_order", "amount", "currency"],
)
def test_payment_identity_mismatches_raise(override, error):
    with pytest.raises(error):
        identity(**override)


def test_order_identity_mismatches_raise():
    ps.check_order_identity(order_source=SIM, order_currency="INR",
                            incoming_source=SIM, incoming_currency="INR")
    with pytest.raises(SourceMismatchError):
        ps.check_order_identity(order_source=RZP, order_currency="INR",
                                incoming_source=SIM, incoming_currency="INR")
    with pytest.raises(DataMismatchError):
        ps.check_order_identity(order_source=SIM, order_currency="INR",
                                incoming_source=SIM, incoming_currency="USD")


# -------------------------------------------------------------- exceptions


def test_error_hierarchy_and_retryable_names():
    assert issubclass(ps.PaymentNotFoundError, ps.RetryablePaymentStateError)
    assert issubclass(ps.PaymentNotCapturedError, ps.RetryablePaymentStateError)
    for terminal in (ps.EventNotFoundError, ps.SourceMismatchError, ps.DataMismatchError,
                     ps.RefundConflictError, ps.RefundExceedsPaymentError,
                     ps.UnsupportedEventTypeError):
        assert issubclass(terminal, ps.TerminalPaymentStateError)
        assert terminal.__name__ not in ps.RETRYABLE_ERROR_NAMES
    assert ps.RETRYABLE_ERROR_NAMES == {
        "PaymentNotFoundError", "PaymentNotCapturedError", "IntegrityError", "OperationalError",
    }


def test_decisions_are_immutable():
    d = decide_payment_transition(None, authorized_at=None, captured_at=None, failed_at=None,
                                  incoming=C, event_time=t(1))
    with pytest.raises(Exception):
        d.new_status = P.FAILED  # frozen dataclass