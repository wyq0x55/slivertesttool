"""LAN Test Matrix ``/api/v1`` blueprints (split from the former God module)."""

from .ai import bp as ai_bp
from .auth import bp as auth_bp
from .projects_items import bp as projects_bp
from .tasks import bp as tasks_bp
from .curves import bp as curves_bp
from .admin_db import bp as admin_db_bp
from .admin_console import bp as admin_console_bp
from .me import bp as me_bp
from .sources import bp as sources_bp
from .ut_pipeline import bp as ut_bp

BLUEPRINTS = (auth_bp, projects_bp, tasks_bp, curves_bp, admin_db_bp, admin_console_bp,
              me_bp, ai_bp, ut_bp, sources_bp)

__all__ = [
    "auth_bp", "projects_bp", "tasks_bp", "curves_bp", "admin_db_bp", "admin_console_bp",
    "me_bp", "ai_bp", "ut_bp", "sources_bp", "BLUEPRINTS",
]
