# Import every model so Base.metadata is complete (used by Alembic and tests).
from app.models.base import Base
from app.modules.activity.models import ActivityLog
from app.modules.invites.models import WorkspaceInvite
from app.modules.users.models import User, UserIntegration
from app.modules.whatsapp.models import WhatsAppMessageLog
from app.modules.workspaces.models import Workspace, WorkspaceMember

__all__ = [
    "ActivityLog",
    "Base",
    "User",
    "UserIntegration",
    "WhatsAppMessageLog",
    "Workspace",
    "WorkspaceInvite",
    "WorkspaceMember",
]
