"""HTML page routes for the LAN Test Matrix editor.

These render thin shells; all data flows through ``/api/v1`` via fetch so the
same server-side authority applies. Auth state lives in the session cookie
(HttpOnly, SameSite=Lax).
"""

from __future__ import annotations

import hmac
import os

from flask import (Blueprint, current_app, g, redirect, render_template, request,
                   session, url_for)

from ..services.lanmatrix import permissions, service, settings

pages_bp = Blueprint(
    "lanmatrix_pages", __name__, url_prefix="/lanmatrix",
    template_folder="../templates",
)


def _current_user():
    uid = session.get("lm_user_id")
    if uid is None:
        return None
    if not hasattr(g, "_page_user"):
        g._page_user = service.get_user(uid)
    user = g._page_user
    return user if (user and user.is_active) else None


def _project(project_id: int):
    if not hasattr(g, "_page_projects"):
        g._page_projects = {}
    if project_id not in g._page_projects:
        p = service.get_project(project_id)
        g._page_projects[project_id] = p if (p and p.deleted_at is None) else None
    return g._page_projects[project_id]


def _is_ut(proj) -> bool:
    return bool(proj) and proj.project_type == "unit_test"


@pages_bp.context_processor
def _upload_display_namespace():
    """Public browser UI namespace, rotated on login; never expose a credential."""
    csrf = session.get("csrf_token")
    if not csrf or not session.get("lm_user_id"):
        return {}
    # Domain-separated one-way tag. Neither this value nor the counters stored
    # under it are accepted by any API as authentication, CSRF or job evidence.
    tag = hmac.digest(csrf.encode(), b"model-upload-display/v1", "sha256").hex()[:32]
    return {"upload_display_scope": tag}


@pages_bp.context_processor
def _inject_project():
    """Give every project-scoped page its project.

    The sidebar and the settings tab strip are shared by both project types and
    differ only in a few entries, so they need ``project.project_type`` on every
    page. Most routes used to pass only ``project_id``; the settings pages then
    fell back to the Silver navigation even inside a unit-test project.
    Explicit ``render_template`` arguments still take precedence.
    """
    project_id = (request.view_args or {}).get("project_id")
    if not project_id:
        return {}
    proj = _project(project_id)
    user = _current_user()
    role = service.role_in_project(project_id, user) if proj and user else None
    capabilities = {
        key: permissions.can(capability, role, is_system_admin=bool(user and user.is_system_admin))
        for key, capability in (
            ("view", "project.view"), ("configure", "project.edit"),
            ("edit", "item.edit"), ("review", "item.review"),
            ("audit", "audit.view"), ("trash", "trash.view"),
            ("manage_fields", "field.manage"), ("manage_members", "project.members"),
            ("upload_sources", "source.upload"), ("delete_sources", "source.delete"),
        )
    }
    return {
        "project": proj.to_dict() if proj else None,
        "project_capabilities": capabilities,
    }


@pages_bp.before_request
def _force_password_change():
    """Keep a default-password session on the change form until it is replaced."""
    user = _current_user()
    if user is None or not user.must_change_password:
        return None
    if request.endpoint in {
            "lanmatrix_pages.password", "lanmatrix_pages.logout", "lanmatrix_pages.login"}:
        return None
    return redirect(url_for("lanmatrix_pages.password"))


@pages_bp.get("/login")
def login():
    user = _current_user()
    if user is not None:
        target = "lanmatrix_pages.password" if user.must_change_password else "lanmatrix_pages.projects"
        return redirect(url_for(target))
    return render_template(
        "lanmatrix/login.html", allow_registration=settings.ALLOW_REGISTRATION)


@pages_bp.get("/password")
def password():
    """Self-service password change, and the only page while a change is required."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    return render_template(
        "lanmatrix/password.html",
        password_min_len=settings.PASSWORD_MIN_LEN,
        must_change=bool(user.must_change_password),
    )


@pages_bp.get("/register")
def register():
    """Self-service registration page for LAN users."""
    if _current_user() is not None:
        return redirect(url_for("lanmatrix_pages.projects"))
    if not settings.ALLOW_REGISTRATION:
        return redirect(url_for("lanmatrix_pages.login"))
    return render_template(
        "lanmatrix/register.html",
        password_min_len=settings.PASSWORD_MIN_LEN,
        needs_approval=(settings.REGISTRATION_DEFAULT_STATUS != "active"),
    )


@pages_bp.get("/logout")
def logout():
    """Convenience GET logout for links in the shared navigation."""
    session.clear()
    return redirect(url_for("lanmatrix_pages.login"))


@pages_bp.get("/")
def home():
    if _current_user() is None:
        return redirect(url_for("lanmatrix_pages.login"))
    return redirect(url_for("lanmatrix_pages.workspace"))


@pages_bp.get("/home")
def workspace():
    """Cross-project workspace — the post-login landing page.

    Previously login dropped straight into the project *list*, which answers
    "what projects exist" but not "what needs my attention", so the user had to
    pick a project and drill in before seeing anything actionable. This page
    aggregates across every project the user can see.
    """
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    # ``univer_available`` is passed because the workspace task list now hosts
    # the same 手顺 dialog as the project task list, and that dialog falls back
    # to the plain grid when the Univer bundle is not vendored in.
    univer_esm_available = _univer_esm_bundle_available()
    univer_available = _univer_bundle_available() or univer_esm_available
    return render_template(
        "lanmatrix/home.html", user=user.to_dict(),
        univer_available=univer_available,
        univer_esm_available=univer_esm_available)


@pages_bp.get("/tokens")
def api_tokens():
    """Personal API tokens for the CLI and agents."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    return render_template("lanmatrix/tokens.html", user=user.to_dict())


@pages_bp.get("/admin/db")
def admin_db():
    """PostgreSQL management console — bootstrap admin account only."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if not user.is_bootstrap_admin:
        return redirect(url_for("lanmatrix_pages.projects"))
    return render_template("lanmatrix/admin_db.html", user=user.to_dict())


@pages_bp.get("/admin")
def admin_console():
    """System administration console (accounts, models, license, tasks).

    Replaces the ADMIN_TOKEN-gated admin page: authority now comes from the
    logged-in System Administrator account, so no separate token is needed.
    """
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if not user.is_system_admin:
        return redirect(url_for("lanmatrix_pages.projects"))
    return render_template("lanmatrix/admin.html", user=user.to_dict())


@pages_bp.get("/projects")
def projects():
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    return render_template("lanmatrix/projects.html", user=user.to_dict())


def _univer_bundle_available() -> bool:
    """True when the Vite-built Univer Sheets bundle has been vendored.

    Univer Sheets is the primary editing engine for the Test Matrix (spreadsheet
    copy/paste, block paste, batch cell fill). When the bundle is present the
    editor loads it; when it is missing, grid.js shows a banner and degrades to
    the built-in offline grid so the app is never bricked. Build it with
    ``cd frontend && npm install && npm run build``.
    """
    bundle = os.path.join(
        current_app.root_path, "static", "vendor", "univer", "univer.full.umd.js")
    return os.path.isfile(bundle)


def _univer_esm_bundle_available() -> bool:
    """True when the code-split ESM Univer entry bundle has been vendored."""
    bundle = os.path.join(
        current_app.root_path, "static", "vendor", "univer", "esm", "univer-core.js")
    return os.path.isfile(bundle)


def _collab_bundle_available() -> bool:
    """True when the Vite-built Yjs collaboration bundle has been vendored.

    Gates the optional real-time (multi-user) editing layer. When present the
    editor loads it and, if it can also reach the collab WebSocket server
    (``run_collab.py``) and mint a room token, drives edits through the shared
    Y.Doc; otherwise it silently stays on the classic REST + polling path. Build
    it with ``cd frontend && npm install && npm run build`` (or ``build:collab``).
    """
    bundle = os.path.join(
        current_app.root_path, "static", "vendor", "collab", "collab.umd.js")
    return os.path.isfile(bundle)


@pages_bp.get("/projects/<int:project_id>")
def editor(project_id: int):
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    proj = _project(project_id)
    if _is_ut(proj):
        return redirect(url_for("lanmatrix_pages.ut_pipeline", project_id=project_id))
    esm_ready = _univer_esm_bundle_available()
    return render_template(
        "lanmatrix/editor.html", user=user.to_dict(), project_id=project_id,
        project=proj.to_dict() if proj else None,
        univer_available=_univer_bundle_available() or esm_ready,
        univer_esm_available=esm_ready,
        collab_available=_collab_bundle_available())


def _charts_bundle_available() -> bool:
    """True when the ECharts bundle has been vendored.

    Gates the optional charting layer on the project dashboard. When absent the
    page still renders every figure as numeric summary cards, so a missing
    bundle costs the visualisation, not the data.
    """
    bundle = os.path.join(
        current_app.root_path, "static", "vendor", "charts", "echarts.min.js")
    return os.path.isfile(bundle)


@pages_bp.get("/projects/<int:project_id>/dashboard")
def project_dashboard(project_id: int):
    """Per-project progress dashboard. Members only; the API enforces
    membership, the page is a thin shell."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    proj = _project(project_id)
    return render_template(
        "lanmatrix/dashboard.html", user=user.to_dict(),
        project_id=project_id,
        project=proj.to_dict() if proj else None,
        charts_available=_charts_bundle_available())


@pages_bp.get("/projects/<int:project_id>/ai")
def ai_drafts(project_id: int):
    """AI draft review shell. The API enforces project capabilities."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    proj = _project(project_id)
    if _is_ut(proj):
        return redirect(url_for("lanmatrix_pages.ut_pipeline", project_id=project_id))
    return render_template(
        "lanmatrix/ai_drafts.html", user=user.to_dict(), project_id=project_id,
        project=proj.to_dict() if proj else None)


@pages_bp.get("/projects/<int:project_id>/tasks")
def project_tasks(project_id: int):
    """Per-project 任务与运行 page. Members only; the API enforces membership,
    the page is a thin shell.

    Both project types share this destination; only the run model differs:
    Silver runs uploaded test ids on a .sil model, a unit-test project runs
    ut-agent jobs (generate → LLVM execute → check → repair) that end at a
    human review gate.
    """
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    proj = _project(project_id)
    univer_esm_available = _univer_esm_bundle_available()
    univer_available = _univer_bundle_available() or univer_esm_available
    if _is_ut(proj):
        return render_template(
            "lanmatrix/ut_tasks.html", user=user.to_dict(),
            project_id=project_id, project=proj.to_dict(),
            univer_available=univer_available,
            univer_esm_available=univer_esm_available)
    return render_template(
        "lanmatrix/project_tasks.html", user=user.to_dict(),
        project_id=project_id,
        project=proj.to_dict() if proj else None,
        univer_available=univer_available,
        univer_esm_available=univer_esm_available)


@pages_bp.get("/projects/<int:project_id>/ut")
def ut_pipeline(project_id: int):
    """实施一览 of a unit-test project: the functions to test, read from the
    project index, and the entry point for queueing them. Plays the role the
    测试矩阵 plays for a Silver project."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    proj = _project(project_id)
    if proj and not _is_ut(proj):
        return redirect(url_for("lanmatrix_pages.editor", project_id=project_id))
    return render_template(
        "lanmatrix/ut_pipeline.html", user=user.to_dict(), project_id=project_id,
        project=proj.to_dict() if proj else None)


@pages_bp.get("/projects/<int:project_id>/settings")
def project_settings(project_id: int):
    """Entry point for the project settings area.

    The sidebar links here rather than to a specific tab so that the rail
    carries one 设置 destination instead of five siblings. There is no page of
    its own: an empty landing screen whose only content is the tab strip would
    cost every user an extra click, so this redirects to the first tab.
    """
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    project = _project(project_id)
    if _is_ut(project):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    if project is not None and project.project_type == "silver_books":
        return redirect(url_for("lanmatrix_pages.books_page", project_id=project_id))
    return redirect(url_for("lanmatrix_pages.fields", project_id=project_id))


@pages_bp.get("/projects/<int:project_id>/settings/binding")
def ut_binding(project_id: int):
    """项目绑定 tab of a unit-test project: the ut-agent manifest, index CSV,
    Product root and the model-repair limit. Takes the slot that
    字段配置 / 模型管理 hold for a Silver project."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if not _is_ut(_project(project_id)):
        return redirect(url_for("lanmatrix_pages.fields", project_id=project_id))
    return render_template(
        "lanmatrix/ut_binding.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/settings/books")
def books_page(project_id: int):
    """多式样书项目的书注册表：名称、固定模型版本与数据量。"""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    project = _project(project_id)
    if project is None or project.project_type != "silver_books":
        return redirect(url_for("lanmatrix_pages.models_page", project_id=project_id))
    return render_template(
        "lanmatrix/books.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/members")
def members(project_id: int):
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    return render_template(
        "lanmatrix/members.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/fields")
def fields(project_id: int):
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if _is_ut(_project(project_id)):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    return render_template(
        "lanmatrix/fields.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/models")
def models_page(project_id: int):
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if _is_ut(_project(project_id)):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    return render_template(
        "lanmatrix/models.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/sources")
def sources_page(project_id: int):
    """Source code & test environment snapshot management for Silver projects."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if _is_ut(_project(project_id)):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    return render_template(
        "lanmatrix/sources.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/models/upload")
def model_upload_page(project_id: int):
    """Keep the single multipart transfer alive across navigation in the original tab."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    project = _project(project_id)
    if _is_ut(project):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    if not project or not permissions.can("model.manage", service.role_in_project(project_id, user),
                                          is_system_admin=user.is_system_admin):
        return redirect(url_for("lanmatrix_pages.models_page", project_id=project_id))
    return render_template(
        "lanmatrix/model_upload.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/exec")
def exec_config_page(project_id: int):
    """执行配置 tab of a Silver project: the run defaults that used to live in
    the matrix editor's toolbar (车规洁净室 / 默认信号集) plus the AI procedure
    generator, which needs a saved-row selection the settings page lacks a grid
    for and therefore takes explicit row ids."""
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if _is_ut(_project(project_id)):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    return render_template(
        "lanmatrix/exec_config.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/audit")
def audit_page(project_id: int):
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    return render_template(
        "lanmatrix/audit.html", user=user.to_dict(), project_id=project_id)


@pages_bp.get("/projects/<int:project_id>/trash")
def trash_page(project_id: int):
    user = _current_user()
    if user is None:
        return redirect(url_for("lanmatrix_pages.login"))
    if _is_ut(_project(project_id)):
        return redirect(url_for("lanmatrix_pages.ut_binding", project_id=project_id))
    # The capabilities are resolved here rather than guessed in JavaScript: the
    # API enforces them regardless, and a "彻底删除" button that always 403s is
    # worse than no button at all.
    role = service.role_in_project(project_id, user)
    admin = user.is_system_admin
    return render_template(
        "lanmatrix/trash.html", user=user.to_dict(), project_id=project_id,
        can_restore=permissions.can("trash.restore", role,
                                    is_system_admin=admin),
        can_purge=permissions.can("trash.purge", role, is_system_admin=admin))
