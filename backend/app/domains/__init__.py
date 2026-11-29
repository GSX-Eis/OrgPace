"""Register all domain tables with SQLModel metadata."""

from app.domains.access_token import models as access_token
from app.domains.account import models as account
from app.domains.admin_assistant import models as admin_assistant
from app.domains.audit import models as audit
from app.domains.bot import models as bot
from app.domains.capability import models as capability
from app.domains.capacity import models as capacity
from app.domains.change_request import models as change_request
from app.domains.collab import models as collab
from app.domains.drafting import models as drafting
from app.domains.evidence import models as evidence
from app.domains.im import models as im
from app.domains.inbox import models as inbox
from app.domains.model import models as model
from app.domains.org import models as org
from app.domains.planning import models as planning
from app.domains.profile import models as profile
from app.domains.review import models as review
from app.domains.setup import models as setup
from app.domains.source import models as source
from app.domains.work import models as work
from app.worker import models as worker

__all__ = [
    "access_token",
    "account",
    "admin_assistant",
    "audit",
    "bot",
    "capability",
    "capacity",
    "change_request",
    "collab",
    "drafting",
    "evidence",
    "inbox",
    "im",
    "model",
    "org",
    "planning",
    "profile",
    "review",
    "setup",
    "source",
    "work",
    "worker",
]
