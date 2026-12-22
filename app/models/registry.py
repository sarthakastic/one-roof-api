# Import every model so Base.metadata is complete (used by Alembic and tests).
from app.models.base import Base
from app.modules.users.models import User, UserIntegration
from app.modules.whatsapp.models import WhatsAppMessageLog

__all__ = ["Base", "User", "UserIntegration", "WhatsAppMessageLog"]
