"""Application configuration.

Values are read from environment variables (optionally loaded from a ``.env``
file via python-dotenv) with safe defaults so the platform starts out of the
box on an internal network. Configuration is intentionally centralised here so
both the web process (``run_web.py``) and the Huey worker (``run_worker.py``)
share one source of truth.
"""

from __future__ import annotations

import os
from pathlib import Path

try:  # optional; harmless if python-dotenv is absent
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # noqa: BLE001
    pass


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    token = value.strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off", ""):
        return False
    # Accept any other numeric value (e.g. "4") as a truthy flag so a
    # misconfig like SILVER_POOL_ENABLED=4 does not silently disable it.
    try:
        return int(token) != 0
    except ValueError:
        return default


def _as_int(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


# Project root = directory that contains the ``app`` package.
BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    """Flask + platform configuration."""

    # --- Flask ---
    # Static revisions follow on-disk updates; revalidate cached templates too
    # so a running web process cannot combine old markup with new scripts.
    TEMPLATES_AUTO_RELOAD = True
    # Sentinel: the insecure fallback used only when SECRET_KEY is unset. The app
    # factory refuses to start with this value unless explicitly allowed for a
    # throwaway/dev run (LM_ALLOW_INSECURE_SECRET=1), because both the session
    # cookie and the collab WebSocket tokens are signed with it — a known key
    # means forgeable admin sessions and project-room tokens.
    INSECURE_SECRET_SENTINEL = "change-me-internal-secret"
    SECRET_KEY = os.environ.get("SECRET_KEY", INSECURE_SECRET_SENTINEL)
    ALLOW_INSECURE_SECRET = _as_bool(os.environ.get("LM_ALLOW_INSECURE_SECRET"), False)
    # Session cookie hardening (LAN Test Matrix auth). HttpOnly blocks JS access;
    # SameSite=Lax mitigates CSRF; Secure stays off for plain-HTTP LAN unless a
    # TLS terminator is in front (set SESSION_COOKIE_SECURE=1 then).
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _as_bool(os.environ.get("SESSION_COOKIE_SECURE"), False)
    import datetime as _dt
    PERMANENT_SESSION_LIFETIME = _dt.timedelta(
        hours=_as_int(os.environ.get("SESSION_HOURS"), 12)
    )

    # --- Storage roots ---
    INSTANCE_DIR = Path(os.environ.get("INSTANCE_DIR", BASE_DIR / "instance"))
    UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", BASE_DIR / "uploads"))
    REPORT_DIR = Path(os.environ.get("REPORT_DIR", BASE_DIR / "reports"))
    WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", BASE_DIR / "instance" / "workspaces"))
    SOURCE_DIR = Path(os.environ.get("SOURCE_DIR", WORKSPACE_DIR / "project_sources"))
    # Where the admin-configured ``.sil`` plant model is stored (uploaded once
    # via the admin page and shared by every test run).
    MODEL_DIR = Path(os.environ.get("MODEL_DIR", BASE_DIR / "instance" / "model"))

    # --- Application logging (see ``app.logging_setup``) ---
    # Every process writes a rotating file here in addition to the console, so a
    # restart no longer takes the evidence with it. One file per process role
    # (web.log / worker.log / collab.log / cli.log) keeps three concurrently
    # running processes from interleaving into a single handle -- on Windows a
    # shared rotating handle cannot be renamed while another process holds it.
    LOG_DIR = Path(os.environ.get("LOG_DIR", BASE_DIR / "instance" / "logs"))
    #: Root level for the application's own loggers.
    LOG_LEVEL = (os.environ.get("LOG_LEVEL") or "INFO").upper()
    #: Console level; defaults to LOG_LEVEL. Set higher to keep the terminal
    #: quiet while the file still records everything.
    LOG_CONSOLE_LEVEL = (os.environ.get("LOG_CONSOLE_LEVEL") or "").upper()
    #: Level for chatty third-party loggers (sqlalchemy, werkzeug, huey, uvicorn).
    LOG_THIRD_PARTY_LEVEL = (
        os.environ.get("LOG_THIRD_PARTY_LEVEL") or "WARNING").upper()
    LOG_MAX_BYTES = _as_int(os.environ.get("LOG_MAX_BYTES"), 10 * 1024 * 1024)
    LOG_BACKUP_COUNT = _as_int(os.environ.get("LOG_BACKUP_COUNT"), 10)
    #: Set to 0 to disable file logging entirely (console only).
    LOG_TO_FILE = _as_bool(os.environ.get("LOG_TO_FILE"), True)

    # --- Database (PostgreSQL only) ---
    # The platform runs exclusively on PostgreSQL (the former bundled-SQLite
    # option has been removed). ``DATABASE_URL`` is a standard SQLAlchemy DSN;
    # the LAN-friendly default targets a local PostgreSQL so a single-node pilot
    # works out of the box once the server is provisioned.
    #
    #   DATABASE_URL=postgresql+psycopg2://user:pass@dbhost:5432/silvetestapp
    #
    DEFAULT_DATABASE_URL = (
        "postgresql+psycopg2://postgres:postgres@localhost:5432/silvetestapp"
    )
    SQLALCHEMY_DATABASE_URI = (
        os.environ.get("DATABASE_URL", "").strip() or DEFAULT_DATABASE_URL
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # PostgreSQL connection pool tuned for the web + worker processes sharing one
    # LAN database server. ``pool_pre_ping`` transparently drops connections that
    # died across a network blip or a server restart.
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "hide_parameters": True,  # app_settings can contain service credentials
        "pool_recycle": 1800,
        "pool_size": 10,
        "max_overflow": 20,
    }

    # --- Huey task queue (PostgreSQL-backed via peewee/SqlHuey) ---
    # The queue lives in the same PostgreSQL server as the application data
    # (huey's own tables), so no separate broker (Redis/RabbitMQ) and no local
    # SQLite file are required. By default it reuses ``DATABASE_URL``; set
    # ``HUEY_DATABASE_URL`` to point the queue at a different database.
    HUEY_DATABASE_URL = (
        os.environ.get("HUEY_DATABASE_URL", "").strip() or SQLALCHEMY_DATABASE_URI
    )
    # Name of the huey queue (also used as the table prefix in PostgreSQL).
    HUEY_NAME = os.environ.get("HUEY_NAME", "silvetestapp")
    # Dedicated Huey queue name & consumer threads physically isolating UT
    # compilation and AI generation from Silver simulation license waits.
    HUEY_AUX_NAME = os.environ.get("HUEY_AUX_NAME", "").strip() or f"{HUEY_NAME}_aux"
    HUEY_AUX_WORKERS = _as_int(os.environ.get("HUEY_AUX_WORKERS"), 4)
    # Worker process concurrency. Keep this comfortably above the license
    # limit; the effective number of concurrent Silver runs is enforced by the
    # runtime-adjustable DB license gate, not by this pool size.
    HUEY_WORKERS = _as_int(os.environ.get("HUEY_WORKERS"), 16)
    # Consumer threads reserved for non-Silver jobs (UT pipeline + AI generation)
    # so queued Silver license waiters cannot starve interactive background jobs.
    HUEY_RESERVED_WORKERS = _as_int(os.environ.get("HUEY_RESERVED_WORKERS"), 4)

    # --- License / concurrency ---
    # Startup default for the maximum number of concurrent Silver executions.
    # May be changed at runtime from the admin page; the effective value is then
    # persisted in the database and applied live (no worker restart needed).
    LICENSE_LIMIT = _as_int(os.environ.get("LICENSE_LIMIT"), 4)

    # --- Silver runner ---
    # "silver" -> real Synopsys Silver backend (requires SILVER_HOME).
    # "mock"   -> deterministic simulation (demo / CI / no license).
    RUNNER_BACKEND = os.environ.get("RUNNER_BACKEND", "mock")
    DEFAULT_SIL_RELPATH = os.environ.get("DEFAULT_SIL_RELPATH", "model.sil")
    EXECUTION_TIMEOUT = _as_int(os.environ.get("EXECUTION_TIMEOUT"), 5000)
    SILVER_GUI = _as_bool(os.environ.get("SILVER_GUI"), False)
    # Hard cap on per-run output.csv size in bytes (512 MiB default; 0 disables).
    # Protects worker disk and curve indexing when a plant model exports thousands
    # of signals without an output.txt signal-selection allowlist.
    SILVER_MAX_CSV_BYTES = _as_int(
        os.environ.get("SILVER_MAX_CSV_BYTES"), 512 * 1024 * 1024
    )

    # --- Pre-warmed Silver instance pool ---
    # When enabled, the worker creates Silver instances on demand and reuses
    # them for every test (see app.runners.silver_pool), removing repeated
    # per-test Silver launch costs. Set
    # SILVER_POOL_ENABLED=0 to fall back to launching a dedicated instance per
    # test (the classic behaviour).
    SILVER_POOL_ENABLED = _as_bool(os.environ.get("SILVER_POOL_ENABLED"), True)
    # Whether the worker eagerly warms the pool on start-up (vs. lazily on first
    # demand). Disabled by default so an idle platform does not reserve licenses
    # at start-up. Set to 1 to opt into eager warming and license reservation.
    SILVER_POOL_PREWARM = _as_bool(os.environ.get("SILVER_POOL_PREWARM"), False)
    # How often (seconds) the worker reconciles the pool size with the runtime
    # license limit (which an admin may change live).
    SILVER_POOL_RECONCILE_SECONDS = float(
        os.environ.get("SILVER_POOL_RECONCILE_SECONDS", "5")
    )
    # Automatically retire a pooled Silver instance after this many runs so any
    # unreset C/C++ DLL static state, heap growth, or FPU mode drift cannot
    # accumulate indefinitely (0 disables automatic retirement).
    SILVER_MAX_RUNS_PER_INSTANCE = _as_int(
        os.environ.get("SILVER_MAX_RUNS_PER_INSTANCE"), 50
    )
    # Clean-room qualification mode (ASPICE SWE.4-SWE.6): when enabled, every
    # pooled run acquires a fresh cold instance (runs == 0) and retires it upon
    # completion, guaranteeing zero cross-case memory/DLL state carryover.
    SILVER_CLEAN_ROOM = _as_bool(os.environ.get("SILVER_CLEAN_ROOM"), False)
    # Directory where each pooled instance keeps its stable console-log file.
    POOL_DIR = Path(os.environ.get("POOL_DIR", BASE_DIR / "instance" / "pool"))

    # --- Silver shutdown cleanup ---
    # Normal shutdown disposes the pool instances owned by this worker. A
    # machine-wide image-name sweep cannot distinguish unrelated/manual Silver
    # sessions, so keep it disabled unless this is a dedicated Silver host and
    # an emergency orphan-process fallback is explicitly desired.
    SILVER_KILL_ON_EXIT = _as_bool(os.environ.get("SILVER_KILL_ON_EXIT"), False)
    # Image names swept by the exit cleanup (comma-separated). Defaults cover the
    # common Synopsys Silver executables on Windows.
    SILVER_PROCESS_IMAGE_NAMES = [
        n.strip() for n in os.environ.get(
            "SILVER_PROCESS_IMAGE_NAMES", "silver.exe,silver64.exe,SilverSim.exe"
        ).split(",") if n.strip()
    ]

    # --- Unit-test pipeline (ut-agent + Clang/LLVM) ---
    # ut-agent is an external, separately versioned checkout invoked only via
    # ``python -m ut_agent bridge ...`` (JSON contract); it is never imported.
    UT_AGENT_ROOT = os.environ.get("UT_AGENT_ROOT", "")
    UT_AGENT_PYTHON = os.environ.get("UT_AGENT_PYTHON", "")
    UT_AGENT_EXTRACTOR = os.environ.get("UT_AGENT_EXTRACTOR", "")
    # Seconds. Generation covers the whole-project extraction of a batch.
    UT_GENERATE_TIMEOUT = _as_int(os.environ.get("UT_GENERATE_TIMEOUT"), 3600)
    UT_EXECUTE_TIMEOUT = _as_int(os.environ.get("UT_EXECUTE_TIMEOUT"), 300)
    UT_BRIDGE_TIMEOUT = _as_int(os.environ.get("UT_BRIDGE_TIMEOUT"), 120)
    # Default LLM repair rounds before a job is handed to a human.
    UT_REPAIR_MAX_ROUNDS = _as_int(os.environ.get("UT_REPAIR_MAX_ROUNDS"), 5)
    # Seconds per repair call. A local model serves one request at a time and
    # keeps working after a client gives up, so a short limit cascades.
    UT_REPAIR_TIMEOUT = _as_int(os.environ.get("UT_REPAIR_TIMEOUT"), 900)
    # Allowed execution-server root directories for UT source/CSV browsing and
    # non-admin project bindings (semicolon- or newline-separated on Windows;
    # os.pathsep-separated on POSIX). When empty, browsing and non-admin bindings
    # are confined to an isolated per-project directory under WORKSPACE_DIR.
    UT_ALLOWED_SOURCE_ROOTS = [
        p.strip()
        for chunk in os.environ.get("UT_ALLOWED_SOURCE_ROOTS", "").replace("\n", ";").split(
            ";" if os.name == "nt" else os.pathsep
        )
        for p in (chunk.split(";") if os.name != "nt" else [chunk])
        if p.strip()
    ]
    # Optional server-side allowlist of custom host compiler / llvm-cov /
    # llvm-profdata / profile-runtime executables (semicolon- or newline-separated).
    UT_ALLOWED_TOOLCHAINS = [
        p.strip()
        for p in os.environ.get("UT_ALLOWED_TOOLCHAINS", "").replace("\n", ";").split(";")
        if p.strip()
    ]
    # Optional JSON object mapping named UT toolchain profile IDs (e.g.
    # "llvm-18-win64") to {"label": ..., "host_clang": ..., "host_llvm_cov": ...,
    # "host_llvm_profdata": ..., "host_profile_runtime": ...}.
    UT_TOOLCHAIN_PROFILES = os.environ.get("UT_TOOLCHAIN_PROFILES", "").strip()

    # --- Upload limits ---
    MAX_UPLOAD_BYTES = _as_int(
        os.environ.get("MAX_UPLOAD_BYTES"), 512 * 1024 * 1024  # 512 MiB
    )
    MAX_SOURCE_EXTRACTED_BYTES = _as_int(
        os.environ.get("MAX_SOURCE_EXTRACTED_BYTES"), 1024 * 1024 * 1024  # 1 GiB
    )
    MAX_CONTENT_LENGTH = MAX_UPLOAD_BYTES

    # --- Web server ---
    HOST = os.environ.get("HOST", "0.0.0.0")
    PORT = _as_int(os.environ.get("PORT"), 8080)
    # Waitress buffers request bodies before dispatching Flask. A bounded 64 KiB
    # socket read avoids one poll/read cycle per 8 KiB of a large model upload.
    WEB_RECV_BYTES = 64 * 1024

    # --- Admin ---
    # Administration is authorised solely by the LAN Test Matrix system-admin
    # session (RBAC); the former shared ``ADMIN_TOKEN`` has been removed because
    # its default value allowed any logged-in user to escalate to admin. Grant a
    # user "System Administrator" (see LM_ADMIN_* below) to authorise the admin
    # console and the ``/api/admin/*`` + ``/api/v1/admin/*`` endpoints.

    # --- LAN Test Matrix (online editor) ------------------------------------
    # The formerly self-contained ``lanmatrix`` project is now expanded into the
    # platform service layer (``app.services.lanmatrix``). Every knob it used to
    # hard-code lives here so it is driven by the same ``.env`` as the rest of
    # the platform. The pure service modules read these through the thin
    # :mod:`app.services.lanmatrix.settings` indirection.

    # Bootstrap system administrator, seeded on first start when no system admin
    # exists yet. When LM_ADMIN_PASSWORD is left empty the built-in default is
    # used *and* the admin is forced to change it on first login; setting it
    # explicitly disables that forced change.
    LM_ADMIN_USER = os.environ.get("LM_ADMIN_USER", "admin")
    LM_ADMIN_PASSWORD = os.environ.get("LM_ADMIN_PASSWORD", "")
    LM_ADMIN_DEFAULT_PASSWORD = "Admin@12345"

    # Account lockout: lock an account for LM_LOCK_MINUTES after
    # LM_LOCK_THRESHOLD consecutive failed logins.
    LM_LOCK_THRESHOLD = _as_int(os.environ.get("LM_LOCK_THRESHOLD"), 5)
    LM_LOCK_MINUTES = _as_int(os.environ.get("LM_LOCK_MINUTES"), 15)

    # Server-side pagination for item / audit listings (default and hard cap).
    LM_PAGE_SIZE = _as_int(os.environ.get("LM_PAGE_SIZE"), 100)
    LM_PAGE_SIZE_MAX = _as_int(os.environ.get("LM_PAGE_SIZE_MAX"), 500)

    # Max sample rows returned by a batch search/replace preview.
    LM_BATCH_SAMPLE_LIMIT = _as_int(os.environ.get("LM_BATCH_SAMPLE_LIMIT"), 100)
    # Max import-validation errors echoed back to the client.
    LM_IMPORT_ERROR_LIMIT = _as_int(os.environ.get("LM_IMPORT_ERROR_LIMIT"), 500)

    # User-supplied regex guards (search/replace + field ``pattern`` validation):
    # a hard length cap and a per-match wall-clock timeout (seconds) to bound
    # catastrophic backtracking.
    LM_REGEX_MAX_LEN = _as_int(os.environ.get("LM_REGEX_MAX_LEN"), 200)
    LM_REGEX_TIMEOUT = float(os.environ.get("LM_REGEX_TIMEOUT", "0.25"))

    # Max length of a sanitised uploaded / exported filename base.
    LM_FILENAME_MAX_LEN = _as_int(os.environ.get("LM_FILENAME_MAX_LEN"), 120)

    # Test-Matrix (Excel) bridge defaults: the ID column prefix and the summary
    # sheet name of the round-tripped workbook.
    LM_TM_ID_PREFIX = os.environ.get("LM_TM_ID_PREFIX", "ID;;")
    LM_TM_SUMMARY_SHEET = os.environ.get("LM_TM_SUMMARY_SHEET", "4.TestRequirement")

    # --- Plant-model versioning ---------------------------------------------
    # A model's version label is stamped onto every row it produces a verdict
    # for and is the grouping key of the dashboard's per-version charts, so it
    # is validated rather than accepted as free text (spaces / CJK / slashes are
    # what turn "v1.0" and "v1.0 " into two different releases). Widen the
    # pattern here if your release names need more.
    LM_MODEL_VERSION_PATTERN = os.environ.get(
        "LM_MODEL_VERSION_PATTERN", r"^[A-Za-z0-9._\-+]{1,64}$"
    )

    # --- Result write-back (task -> test matrix row) -------------------------
    # Timezone the 実施日 (exec_date) column and the dashboard's daily buckets
    # are reported in. Everything is stored in UTC; this only decides which
    # calendar day a run is filed under, so a run finished at 23:30 local time
    # is not reported as "the next day".
    LM_DISPLAY_TZ = os.environ.get("LM_DISPLAY_TZ", "Asia/Shanghai").strip()
    # Mirror the originating task key into the row's ログ (log) column so a
    # verdict on the sheet can be traced back to the run that produced it.
    LM_WRITEBACK_LOG_COLUMN = _as_bool(
        os.environ.get("LM_WRITEBACK_LOG_COLUMN"), True)
    # How often (seconds) the collab server drains queued row write-backs into
    # its live Y.Docs. This only sets how soon a committed write shows up in
    # the editor; pending fields are protected from stale flushes meanwhile.
    COLLAB_WRITEBACK_POLL_SECONDS = float(
        os.environ.get("COLLAB_WRITEBACK_POLL_SECONDS", "2.0"))

    # --- In-app notifications ------------------------------------------------
    # Collapsing window, in seconds. 0 (the default) = every event gets its own
    # row. A merged row can carry only ONE link, so a "×50" entry announced 50
    # events and opened exactly one of them; the rest were unreachable. Group
    # keys are per referenced object, so a non-zero window now only folds the
    # very same event delivered twice.
    LM_NOTIFY_GROUP_SECONDS = _as_int(
        os.environ.get("LM_NOTIFY_GROUP_SECONDS"), 0)
    # Read notifications are purged this many days after they were READ (not
    # after they were created -- ageing by creation time deletes an old
    # notification the moment it is finally opened). Unread rows are never aged
    # out: an unread notification is outstanding work.
    LM_NOTIFY_RETENTION_DAYS = _as_int(
        os.environ.get("LM_NOTIFY_RETENTION_DAYS"), 30)
    # Browser poll interval (seconds) for the unread badge.
    LM_NOTIFY_POLL_SECONDS = _as_int(
        os.environ.get("LM_NOTIFY_POLL_SECONDS"), 30)
    # Max notifications returned by one dropdown fetch.
    LM_NOTIFY_PAGE_SIZE = _as_int(os.environ.get("LM_NOTIFY_PAGE_SIZE"), 30)

    # --- Self-service registration (LAN users) ------------------------------
    # Lets users on the internal network create their own account from the login
    # page. A freshly registered account carries no project membership and is
    # not a system administrator, so it can log in but sees nothing until an
    # administrator grants it a project role — a safe default for a LAN tool.
    LM_ALLOW_REGISTRATION = _as_bool(os.environ.get("LM_ALLOW_REGISTRATION"), True)
    # Status assigned to a new self-registered account:
    #   "active"   -> can log in immediately (default, best for trusted LANs);
    #   "disabled" -> created in a pending state; an admin must activate it.
    LM_REGISTRATION_DEFAULT_STATUS = (
        os.environ.get("LM_REGISTRATION_DEFAULT_STATUS", "active").strip().lower()
    )
    # Minimum length enforced for a registration / self-set password.
    LM_PASSWORD_MIN_LEN = _as_int(os.environ.get("LM_PASSWORD_MIN_LEN"), 8)
    # Whitelist pattern a chosen username must fully match.
    LM_USERNAME_PATTERN = os.environ.get(
        "LM_USERNAME_PATTERN", r"^[A-Za-z0-9_.\-]{3,64}$"
    )

    # --- Unified authentication ---
    # When enabled, the *entire* site (the original upload/execute UI, the Test
    # Matrix pages and their APIs) is gated behind the Matrix Editor login. Set
    # GLOBAL_LOGIN_REQUIRED=0 to restore the legacy open behaviour.
    GLOBAL_LOGIN_REQUIRED = str(
        os.environ.get("GLOBAL_LOGIN_REQUIRED", "1")
    ).strip().lower() not in ("0", "false", "no", "off")

    # --- Real-time collaboration (Yjs/CRDT) ---
    # Explicit WebSocket base for the collab server (e.g. "wss://host:1234").
    # When empty the frontend derives it from window.location.
    COLLAB_WS_URL = os.environ.get("COLLAB_WS_URL", "").strip()
    COLLAB_HOST = os.environ.get("COLLAB_HOST", "0.0.0.0").strip() or "0.0.0.0"
    COLLAB_PORT = _as_int(os.environ.get("COLLAB_PORT"), 1234)
    # Room lifecycle: the collab server keeps one in-memory room (Y.Doc +
    # Materializer) per open project. To bound memory on a long-running server,
    # a background sweeper evicts rooms that have had no connected client for
    # COLLAB_ROOM_IDLE_TTL_SECONDS (their state stays durable in PgYStore and is
    # rehydrated on reconnect). Set the TTL to 0 to disable eviction.
    COLLAB_ROOM_IDLE_TTL_SECONDS = _as_int(
        os.environ.get("COLLAB_ROOM_IDLE_TTL_SECONDS"), 900
    )
    # How often (seconds) the sweeper scans rooms for idle eviction.
    COLLAB_ROOM_SWEEP_SECONDS = _as_int(
        os.environ.get("COLLAB_ROOM_SWEEP_SECONDS"), 60
    )
    # --- Single-writer boundary (design doc §1.6 / §12.3) ---
    # The collab server heartbeats live-room presence into lm_collab_presence;
    # the web process reads it to know a project is in "collaborative mode".
    # How often (seconds) the collab server refreshes the presence heartbeat.
    COLLAB_PRESENCE_HEARTBEAT_SECONDS = _as_int(
        os.environ.get("COLLAB_PRESENCE_HEARTBEAT_SECONDS"), 10
    )
    # A presence row counts as "active" only while it is fresher than this (and
    # has connections > 0). Keep it a small multiple of the heartbeat so a
    # crashed collab server lets projects fall back to classic REST quickly.
    COLLAB_PRESENCE_TTL_SECONDS = _as_int(
        os.environ.get("COLLAB_PRESENCE_TTL_SECONDS"), 30
    )
    # Direct REST row mutations on an actively collaborative project are
    # rejected so the CRDT materializer remains the single authoritative writer.
    # Default True: collaboration is started by the all-in-one launcher, so the
    # correctness boundary must be active without an extra deployment flag.
    # Set COLLAB_REST_GUARD=0 only as an explicit rollback escape hatch.
    COLLAB_REST_GUARD = _as_bool(os.environ.get("COLLAB_REST_GUARD"), True)

    # --- SSE ---
    # Optional HTTP base URL of the async collab/SSE gateway (e.g.
    # "http://127.0.0.1:8765"). When set, /api/v1/projects/<id>/tasks/<key>/stream
    # issues a signed 307 redirect so EventSource streams run on uvicorn's async
    # loop with PostgreSQL LISTEN/NOTIFY instead of pinning Waitress WSGI threads.
    COLLAB_SSE_BASE_URL = os.environ.get("COLLAB_SSE_BASE_URL", "").strip()
    # Automatically delegate SSE streams to the local async collab/uvicorn
    # gateway (derived from the browser's request host + COLLAB_PORT) whenever
    # run_collab.py is reachable. Enabled automatically by run.py when collab
    # starts, and safe to enable in split deployments running run_collab.py.
    COLLAB_SSE_AUTO = _as_bool(os.environ.get("COLLAB_SSE_AUTO"), True)
    # How often the SSE endpoint polls task_events for new rows (seconds).
    SSE_POLL_SECONDS = float(os.environ.get("SSE_POLL_SECONDS", "0.5"))
    # Idle heartbeat interval to keep proxies from closing the stream.
    SSE_HEARTBEAT_SECONDS = float(os.environ.get("SSE_HEARTBEAT_SECONDS", "15"))
    # Hard cap on a single SSE connection's lifetime (seconds). A sync WSGI worker
    # is pinned for the whole stream, so an unbounded stream can starve workers
    # and the DB pool. When the cap is hit the server ends the stream cleanly; the
    # browser's EventSource auto-reconnects with Last-Event-ID and resumes with no
    # gap. 0 disables the cap (only safe on an async worker, e.g. gevent).
    SSE_MAX_STREAM_SECONDS = float(os.environ.get("SSE_MAX_STREAM_SECONDS", "1800"))

    # Per-task ``TaskEvent`` retention: keep only this many of the newest events
    # per task. A chatty run emits thousands of LOG rows and they were previously
    # only ever removed when the whole project was deleted, so the table grows
    # unbounded. A daily worker sweep (and an admin-console button) trims each
    # task back to this many rows. Hot-reloadable via ``runtime_config``.
    TASK_EVENT_RETENTION = int(os.environ.get("TASK_EVENT_RETENTION", "5000"))

    # --- Variable curves (task output.csv viewer) ---
    # Defaults only: each value is adjustable live from the admin console.
    #: Largest output.csv the viewer indexes, in MiB.
    CURVE_MAX_FILE_MB = _as_int(os.environ.get("CURVE_MAX_FILE_MB"), 128)
    #: Exact change points returned per signal before a min/max envelope is sent.
    CURVE_POINT_LIMIT = _as_int(os.environ.get("CURVE_POINT_LIMIT"), 5000)
    #: Signals the viewer may show at once.
    CURVE_MAX_LANES = _as_int(os.environ.get("CURVE_MAX_LANES"), 32)
    #: Disk budget of the parsed-index cache, in MiB.
    CURVE_CACHE_MB = _as_int(os.environ.get("CURVE_CACHE_MB"), 512)
    CURVE_CACHE_DIR = Path(os.environ.get("CURVE_CACHE_DIR", INSTANCE_DIR / "cache" / "curves"))

    @classmethod
    def ensure_dirs(cls) -> None:
        for path in (
            cls.INSTANCE_DIR,
            cls.UPLOAD_DIR,
            cls.REPORT_DIR,
            cls.WORKSPACE_DIR,
            cls.SOURCE_DIR,
            cls.MODEL_DIR,
            cls.POOL_DIR,
            cls.LOG_DIR,
            cls.CURVE_CACHE_DIR,
        ):
            Path(path).mkdir(parents=True, exist_ok=True)
