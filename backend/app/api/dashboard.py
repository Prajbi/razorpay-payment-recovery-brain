from collections import Counter, defaultdict

from fastapi import APIRouter

from sqlalchemy import select

from app.api.deps import CurrentMerchant, DbSession
from app.models.action import RecoveryAction
from app.models.investigation import Investigation
from app.models.recommendation import Recommendation


router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def enum_value(value):
    return value.value if hasattr(value, "value") else str(value)


@router.get("/summary")
def dashboard_summary(
    db: DbSession,
    merchant: CurrentMerchant,
):
    investigations = db.scalars(
        select(Investigation)
        .where(Investigation.merchant_id == merchant.id)
        .order_by(Investigation.created_at.desc())
    ).all()

    recommendations = db.scalars(
        select(Recommendation)
        .where(Recommendation.merchant_id == merchant.id)
        .order_by(Recommendation.created_at.desc())
    ).all()

    actions = db.scalars(
        select(RecoveryAction).where(
            RecoveryAction.merchant_id == merchant.id
        )
    ).all()

    recommendations_by_investigation = defaultdict(list)
    for item in recommendations:
        recommendations_by_investigation[str(item.investigation_id)].append({
            "id": str(item.id),
            "action_type": enum_value(item.action_type),
            "status": enum_value(item.status),
            "risk_level": enum_value(item.risk_level),
            "requires_approval": item.requires_approval,
            "priority_score": item.priority_score,
            "expected_recovery_paise": item.expected_recovery_paise,
            "rationale": item.rationale,
            "risks": item.risks,
        })

    active_statuses = {"open", "awaiting_approval"}
    active = [
        item for item in investigations
        if enum_value(item.status).lower() in active_statuses
    ]

    risk_counts = Counter(
        enum_value(item.risk_level).lower() for item in active
    )

    verified_actions = [
        action for action in actions
        if enum_value(action.verification_status).lower() == "verified_paid"
        and action.recovered_amount_paise > 0
    ]

    rows = []
    for item in investigations:
        rows.append({
            "id": str(item.id),
            "order_id": str(item.order_id),
            "payment_id": str(item.payment_id) if item.payment_id else None,
            "status": enum_value(item.status),
            "failure_category": enum_value(item.failure_category),
            "risk_level": enum_value(item.risk_level),
            "verification_status": enum_value(item.verification_status),
            "revenue_at_risk_paise": item.revenue_at_risk_paise,
            "confidence_pct": item.confidence_pct,
            "root_cause": item.root_cause,
            "ai_explanation": item.ai_explanation,
            "ai_provider": item.ai_provider,
            "investigated_at": (
                item.investigated_at.isoformat()
                if item.investigated_at else None
            ),
            "recommendations": recommendations_by_investigation[
                str(item.id)
            ],
        })

    return {
        "merchant": {
            "business_name": merchant.business_name,
            "email": merchant.email,
        },
        "metrics": {
            "active_investigations": len(active),
            "revenue_at_risk_paise": sum(
                item.revenue_at_risk_paise or 0 for item in active
            ),
            "verified_recovered_paise": sum(
                action.recovered_amount_paise for action in verified_actions
            ),
            "total_investigations": len(investigations),
            "pending_approvals": sum(
                1 for item in recommendations
                if enum_value(item.status).lower() == "pending_approval"
            ),
            "risk_distribution": {
                "low": risk_counts["low"],
                "medium": risk_counts["medium"],
                "high": risk_counts["high"],
                "critical": risk_counts["critical"],
            },
        },
        "recovery_actions": {
            "verified_count": len(verified_actions),
            "simulated_count": sum(1 for action in actions if action.simulated),
        },
        "investigations": rows,
        "data_mode": "simulation_and_live_sources",
    }
