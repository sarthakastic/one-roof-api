# Import every model so Base.metadata is complete (used by Alembic and tests).
from app.models.base import Base
from app.modules.activity.models import ActivityLog
from app.modules.ai.models import AiCall
from app.modules.availability.models import AwayPeriod, Presence
from app.modules.calendar.models import FlatEvent
from app.modules.chores.models import Chore, ChoreRotation, ChoreTurn
from app.modules.invites.models import WorkspaceInvite
from app.modules.notifications.models import Notification
from app.modules.requests.models import FavorRequest
from app.modules.telegram.models import TelegramChat, TelegramLinkCode, TelegramProposal
from app.modules.users.models import User, UserIntegration
from app.modules.whatsapp.models import WhatsAppMessageLog
from app.modules.workspaces.models import Workspace, WorkspaceMember

__all__ = [
    "ActivityLog",
    "AiCall",
    "AwayPeriod",
    "Base",
    "Chore",
    "ChoreRotation",
    "ChoreTurn",
    "FavorRequest",
    "FlatEvent",
    "Notification",
    "Presence",
    "TelegramChat",
    "TelegramLinkCode",
    "TelegramProposal",
    "User",
    "UserIntegration",
    "WhatsAppMessageLog",
    "Workspace",
    "WorkspaceInvite",
    "WorkspaceMember",
]
