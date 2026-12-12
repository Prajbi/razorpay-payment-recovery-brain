"""Import every model so SQLAlchemy's registry and Alembic's metadata see them all."""

from app.models.base import DataSource  # noqa: F401
from app.models.merchant import Merchant  # noqa: F401
from app.models.customer import Customer  # noqa: F401
from app.models.simulation import Simulation, SimulationStatus  # noqa: F401
from app.models.order import (  # noqa: F401
    GatewayOrderStatus,
    MerchantOrderStatus,
    Order,
    OrderKind,
)
from app.models.payment import Payment, PaymentMethod, PaymentStatus  # noqa: F401
from app.models.event import EventProcessingStatus, PaymentEvent  # noqa: F401
from app.models.investigation import (  # noqa: F401
    FailureCategory,
    Investigation,
    InvestigationStatus,
)
from app.models.recommendation import Recommendation, RecommendationStatus  # noqa: F401
from app.models.action import ActionStatus, RecoveryAction  # noqa: F401
from app.models.approval import Approval, ApprovalDecision  # noqa: F401
from app.models.audit import ActorType, AuditLog  # noqa: F401