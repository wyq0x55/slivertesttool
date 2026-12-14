# Test Platform

A web-based, streaming test-execution platform for Synopsys Silver, built for
**internal-network / offline** deployment. Select a test-case folder in the
browser, pick the test ids to run, watch the log and progress stream live, and
download the result report — all from a web page, no desktop client.

Pure-Python stack — **no Node.js, Redis, RabbitMQ or Docker required.**

```
Flask 3  +  SQLAlchemy 2 (PostgreSQL)  +  Huey (SqlHuey/PostgreSQL)  +  SSE  +  Bootstrap
Waitress (prod server)  +  Pydantic  +  pytest
```

## Features

- **Folder submission in the browser**: choose your test-case folder; the page
  discovers the test ids inside it (every folder containing a `judge.py`) and you
  tick the ones to run — no manual typing, no desktop client.
- **`lib` / `stdlib` folder upload**: optionally attach your `lib` and `stdlib`
  folders; their contents are used to rewrite each selected `judge.py` into a
  *self-contained* script (the local modules it imports are inlined/replaced),
  so the run needs no library folders on disk.
- **Admin-registered server-side `.sil` models**: an administrator registers one
  or more `.sil` **paths on the server** (not an upload). Testers pick one by
  name when submitting; the model is opened in place and never uploaded.
- **Account-gated admin console**: `/lanmatrix/admin` is available only to a
  logged-in **System Administrator**; there is no shared admin token.
- Task queue with a runtime-adjustable **license/concurrency limit**.
- **Pre-warmed Silver instance pool** — the worker launches `LICENSE_LIMIT`
  empty Silver instances at start-up (each holding one license) and **reuses**
  them for every test instead of launching a new Silver process per run. This
  removes the slow Silver start-up from the critical path (a queued test just
  re-opens the model and reconfigures the modules) and **pre-empts the licenses**
  the moment the platform starts. The pool auto-resizes to the live license
  limit, and disabling it (`SILVER_POOL_ENABLED=0`) restores the classic
  one-process-per-test behaviour. See `app/runners/silver_pool.py`.
- **Realtime** log + progress streaming over Server-Sent Events (SSE).
- **Task list with filtering, sorting, and batch actions**: filter by
  status/submitter/text, sort by any column, and select multiple tasks to
  **download all their reports as one zip** or **cancel them in bulk**.
- Separate **Result** (judge verdict) column: a run can finish yet still carry
  a failing verdict parsed from `jdgrslt.log`, shown independently of the
  execution status. The parser understands the TestCaseCreator judge markers
  (`Step.N is passed/failed`, `Test is Passed`, `Test is failed in StepN`). A
  single `jdgrslt.log` may hold several test cases, so the parser first scopes
  to the task's own `Test case ID.<id> is started!` section — a passing test
  never inherits another case's failure. Only these explicit step/verdict
  markers count, so descriptive text never flips the result.
- Task detail shows a **Judge result** panel that renders `jdgrslt.log` with
  **failing steps highlighted** and a "failed steps only" filter.
- **Test Matrix (Excel import / export)** — an *additive* feature alongside the
  execution flow. Import an Excel test-requirement workbook (e.g.
  `VHILS1_RWS_MCU_Qualification_Test_SYS.xlsx`); the platform parses its summary
  `DB` table and per-category detail sheets into a **test summary table** and its
  **test items** (with procedure steps and input/expected signal headers), stores
  them in the database, and can **export the identical Excel layout** back out.
  The summary side and the detail side are regenerated together so both stay
  consistent (round-trip lossless). See `docs/TEST_MATRIX.md`.
- Duplicate-submission guard (double-clicks don't re-enqueue an active test).
- Per-project model management: register server-side `.sil` paths or upload
  DLL/SBS/PDB bundles, select the current model and keep versioned evidence.
- System-admin console: change the license/runtime settings and manage tasks
  across projects with filter / sort / multi-select controls.
- **単体テスト pipeline**: import a project test index as a 実施一覧, queue
  functions for ut-agent generation, Clang/LLVM execution and machine checks,
  bounded local-LLM repair, and human review of every outcome. See
  `docs/UT_PIPELINE.md`.

## Architecture

### CLI for AI and automation

Run `python -m silver_cli list` to discover existing API operations without a
database connection. The JSON-first CLI supports authenticated calls, explicit
write confirmation, offline dry-runs, multipart uploads, artifact downloads,
SSE and bounded job polling. It reuses the web API's permissions and single-worker
execution flow. See [CLI operator guide](docs/cli.md) for setup, examples and
coverage boundaries.

For a Japanese design-to-Silver workflow, start with the
[SILS workflow Skill](.claude/skills/sils-workflow/SKILL.md). The offline
`python -m sils_workflow.flow --help` commands connect two local-model responses
to the matrix, actual target row and independent CLI readback. They do not
run inference, upload project data or start Silver.

```
Browser ──upload──▶ Flask (run_web.py) ──create Task──▶ PostgreSQL (app data)
                                     └──enqueue──▶ Huey queue (PostgreSQL)
                                                       │
Huey worker (run_worker.py) ◀────consume──────────────┘
   └─ borrow a pre-warmed Silver instance ─ run ─ return it ─ write task_events
Browser ◀── SSE stream (task_events) ── Flask
```

An **optional** third process (`run_collab.py`) adds real-time multi-user
editing to the LAN Test Matrix over WebSocket/CRDT; see *Real-time
collaboration* under **Run**. It is non-breaking — without it the editor uses
classic REST + polling.

**Pre-warmed pool.** On start-up the worker builds a `SilverInstancePool` of
`LICENSE_LIMIT` live Silver instances (each opened on the default registered
model, holding one license). Per test the worker *borrows* an idle instance,
calls `open(model)` + reconfigures the CsvWriter / judge modules (fast), runs,
and *returns* the instance — no process launch. The pool is also the
concurrency gate (at most `LICENSE_LIMIT` instances exist), and a background
reconciler grows/shrinks it when an admin changes the limit at runtime. A run
that is cancelled force-stops its instance, which the pool then disposes and
transparently recreates (re-grabbing the license). Set `SILVER_POOL_ENABLED=0`
to fall back to launching a dedicated instance per test (the DB license gate is
then used instead).

The web and worker processes share one **PostgreSQL** database, which is also
how realtime events flow between them — the worker appends rows to `task_events`
and the SSE endpoint replays them by id cursor. The Huey task queue is stored in
the same PostgreSQL server (`huey.contrib.sql_huey`), so no message broker and no
local SQLite file are involved.

Application PostgreSQL connections explicitly use UTC, preserving other driver
startup options. This keeps timestamp casts, account locks, import expiry and
collaboration heartbeats independent of the database server's local timezone.
`LM_DISPLAY_TZ` still controls presentation only. This connection policy does
not rewrite historical timestamps; ambiguous legacy values require a separately
approved, backed-up investigation rather than an automatic offset correction.

### Engineering boundaries

- `create_app()` constructs the application without persistent bootstrap side
  effects. `run.py` owns the one-shot bootstrap in the all-in-one deployment;
  split deployments run `python manage.py bootstrap` before starting web,
  worker, or collab processes.
- LAN Matrix project-resource HTTP handlers share the stable
  `lanmatrix_projects` blueprint but are split by resource owner. The route
  contract is test-frozen so URLs, methods, and Flask endpoint identities do not
  drift during refactors.
- AI-generated test assets are never authoritative on generation alone. The
  pipeline machine-validates into a draft, exposes the draft for human review,
  and applies approved output through the existing service layer.
- The [owner-selected efficiency pilot](docs/efficiency-pilot.md) has an
  offline-first reporting CLI and explicit read-only audit. It never approves
  assets, starts runs or turns incomplete/synthetic evidence into efficiency claims.
- Dependency ownership is single-path: `pyproject.toml` -> `uv.lock` ->
  generated `requirements.txt`.

## Install (offline)

The validated runtime is **CPython 3.10.18** (matching `pyproject.toml` and CI).
Install the frozen, generated dependency set with:

```bash
python -m pip install -r requirements.txt
```

For a fully offline install, pre-download the wheels on a connected machine:

```bash
python -m pip download -r requirements.txt -d wheels/
python -m pip install --no-index --find-links wheels -r requirements.txt
```

Dependency declarations are maintained only in `pyproject.toml`; `uv.lock`
is the frozen resolution and `requirements.txt` is a generated pip/offline
export. After intentionally changing dependencies, refresh the lock and export:

```bash
uv lock
python scripts/export_requirements.py
```

Do not edit `requirements.txt` by hand. CI verifies both lock freshness and
the generated export.

## Continuous integration

GitHub pull requests run a lightweight CI gate against the parts of the platform
that are reproducible without Synopsys Silver:

- CPython 3.10.18 with the frozen/generated `requirements.txt`
- a real PostgreSQL service (never SQLite) with `RUNNER_BACKEND=mock`
- import/bytecode compilation sanity plus the full pytest suite
- `npm ci` + the production frontend bundle build

GitHub CI intentionally does **not** run real Silver processes, consume licenses,
or execute proprietary DLL/SBS/SIL assets. Those remain an internal/manual
validation gate on a machine with the Silver runtime.

## Run

For a managed Windows LAN installation, see the [Windows deployment guide](docs/windows-deployment.md)
([中文版](docs/windows-deployment.zh-CN.md)) for tagged offline packages, Windows services,
upgrades and rollback.

**Recommended — one command starts everything** (web server + task worker + collaboration server):

```bash
python run.py
```

Open <http://localhost:8080>. `run.py` first performs the one-owner persistent
bootstrap (application + Huey schema, data, and filesystem migrations), then launches the worker and
collaboration server as managed child processes. They stop cleanly on Ctrl+C.

### Why is there a separate worker?

Submitting a task and *executing* it are split on purpose: the web app only
**enqueues** the task, and a **worker** picks it up and runs Silver. That way a
long-running test never blocks the web server or the live SSE log streams, and
you can run several tests concurrently (up to the license limit). `run.py`
manages both for you — you don't have to start two things by hand.

For scaled or service deployments, bootstrap persistent state **once** before
starting independent processes. The standalone process entry points intentionally
do not migrate schema or files:

```bash
python manage.py bootstrap   # exactly one bootstrap owner per deployment/update
python run_web.py             # web/API only
python run_worker.py          # one or more workers
```

Set `START_WORKER=0` and/or `START_COLLAB=0` when the all-in-one launcher should skip those child processes.

### Real-time collaboration (optional third process)

The LAN Test Matrix editor can run a **Yjs/CRDT real-time collaboration** layer
so several people edit the same matrix live (see
`docs/yjs-collab-design.md` / `docs/yjs-collab-checklist.md`). It is **fully
optional and non-breaking**: with the collab process (or its frontend bundle)
absent, the editor stays in classic REST + polling mode.

Waitress is a synchronous WSGI server and **cannot** perform the WebSocket
upgrade, so collaboration runs as its **own ASGI process** (`run_collab.py`,
uvicorn + `pycrdt-websocket`). It reuses the same app factory, database and
`SECRET_KEY`, so it verifies web-minted access tokens and materializes CRDT
changes back into `TestItemRow` through the existing service layer.

```
                      ┌───────────────────────── PostgreSQL (one DB) ─────────────────────────┐
Browser ─HTTP/SSE─▶ Flask (run_web.py, waitress/WSGI) ──REST/SSE──────────────────────────────┤
        └─WebSocket─▶ Collab (run_collab.py, uvicorn/ASGI) ──materialize / lm_collab_doc───────┤
                      Huey worker (run_worker.py) ──task_events─────────────────────────────────┘
```

Run the three processes side by side (all share the one PostgreSQL DB). Run the
bootstrap command once before starting them, and again once after deploying a
version that carries a schema/data migration:

```bash
python manage.py bootstrap  # one owner; finish before processes start
python run_web.py            # 1) web/API/SSE (waitress, default :8080)
python run_worker.py         # 2) task worker(s)
python run_collab.py         # 3) collaboration ASGI server (uvicorn, default :1234)
```

Install the collab-only dependencies (`pycrdt`, `pycrdt-websocket`, `uvicorn`,
`websockets`, …) on the collab host — they are pinned in `requirements.txt` and
**only this process needs them**. For a fully offline install, vendor their
wheels the same way as the base install (see *Install (offline)* above).

> ⚠️ **Always run the collab server with a single worker (`workers=1`).**
> Rooms (`Y.Doc`s) live in process memory; multiple OS workers would each hold a
> divergent copy of the document. `run_collab.py` hard-codes `workers=1`.
> Horizontal scale-out needs a Redis pub/sub relay and is out of scope.

**Reverse proxy.** Terminate TLS at your proxy and route the WebSocket path to
port 1234 with the `Upgrade`/`Connection` headers passed through. Example nginx:

```nginx
# WebSocket -> collab ASGI process (rooms are ws://host:1234/project:{id})
location /collab/ {
    proxy_pass         http://127.0.0.1:1234/;
    proxy_http_version 1.1;
    proxy_set_header   Upgrade    $http_upgrade;   # required for the WS upgrade
    proxy_set_header   Connection "upgrade";       # required for the WS upgrade
    proxy_set_header   Host       $host;
    proxy_read_timeout 3600s;                       # long-lived socket
}

# Everything else -> Flask/waitress web process
location / {
    proxy_pass       http://127.0.0.1:8080;
    proxy_set_header Host $host;
}
```

Then point the frontend at the proxied socket by setting **`COLLAB_WS_URL`**
(e.g. `wss://your-host/collab`) in the web process's environment; when unset the
frontend derives the socket URL from `window.location`.

**Single-writer boundary.** While a project has live collaborators the CRDT
materializer is its **only** structural DB writer. The collab server
heartbeats live-room presence into `lm_collab_presence`, and the web process
reads it to decide whether a project is "collaborative". Structural REST row
mutations (create, delete, move, duplicate, batch) are rejected by default on
an active collaborative project (HTTP `409 COLLAB_ACTIVE`) so REST and CRDT
never fight over `row_order`. A versioned field PATCH is accepted: it commits
an outbox message with the row update, and the collab server mirrors the
changed cells into the live Y.Doc.

While no room is live, REST writes go to the database only. When a room is next
opened from its persisted Y.Doc, the server first reconciles the Doc from the
database (changed cells, new and deleted rows, row order), so offline writes
are never reverted by the editor. The database wins unless the Doc holds edits
that were never materialized (the collab process died before its final flush);
those are kept, except on rows a versioned REST write changed afterwards. If the collab process crashes, its presence row goes
stale within `COLLAB_PRESENCE_TTL_SECONDS` and REST writes resume automatically.
A presence lookup error fails closed with `503 COLLAB_STATE_UNAVAILABLE`; set
`COLLAB_REST_GUARD=0` only as an explicit rollback escape hatch.

Server-side bulk row writes (Excel import commit, I/O extraction and
recycle-bin item restore) add or revive rows the live Y.Doc does not contain,
so the next materializer flush would delete them again. They are refused with
`409 COLLAB_ACTIVE` while a room is active, with one exception: the
collaborative editor itself sends `X-Collab-Reconcile: 1` on import commit and
I/O extraction, then reconciles the affected sheet back into the shared Y.Doc
via `resyncSheetFromDb`. Other callers (the project list import, the recycle
bin page, the CLI) must wait until the room is no longer active.

Collab-related environment variables (all optional):

| Variable | Default | Purpose |
|---|---|---|
| `COLLAB_HOST` / `COLLAB_PORT` | `0.0.0.0` / `1234` | Bind address of `run_collab.py`. |
| `COLLAB_WS_URL` | *(derive from page)* | Explicit WS base handed to the browser (e.g. `wss://host/collab`). |
| `COLLAB_REST_GUARD` | `1` | Reject REST row writes on active collaborative projects; set `0` only to disable the boundary. |
| `COLLAB_PRESENCE_HEARTBEAT_SECONDS` | `10` | How often the collab server refreshes presence. |
| `COLLAB_PRESENCE_TTL_SECONDS` | `30` | How long a presence row stays "active" without a refresh. |
| `COLLAB_ROOM_IDLE_TTL_SECONDS` | `900` | Evict an idle (client-less) room after this long (`0` disables). |
| `COLLAB_ROOM_SWEEP_SECONDS` | `60` | Idle-room sweep interval. |

> **Frontend build.** The collaboration client bundle
> (`app/static/vendor/collab/collab.umd.js`) must be built on a networked
> machine with `cd frontend && npm install && npm run build` (the sandbox has no
> npm). If the bundle is absent the editor stays in classic mode.

Configuration is via environment variables (optionally a `.env` file); see
`.env.example`. Key settings: `RUNNER_BACKEND` (`mock` for demo, `silver` for
the real backend requiring `SILVER_HOME`), `LICENSE_LIMIT`,
`LM_ADMIN_USER`/`LM_ADMIN_PASSWORD` (bootstrap System Administrator),
`HOST`/`PORT`.

### Application logs

All three processes configure Python logging exactly once, through
`app/logging_setup.py`, at startup. Each writes a **rotating file named after
its role** — `web.log`, `worker.log`, `collab.log` (plus `cli.log` for scripts
and shells) — so no two processes ever share a rotating handle, which would
corrupt the rollover on Windows. Console output is unchanged.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LOG_DIR` | `instance/logs` | Directory holding the rotating log files. |
| `LOG_LEVEL` | `INFO` | Level for the application's own loggers. |
| `LOG_CONSOLE_LEVEL` | *(follows `LOG_LEVEL`)* | Console-only level, e.g. `WARNING` to keep a terminal quiet while the file stays verbose. |
| `LOG_THIRD_PARTY_LEVEL` | `WARNING` | Ceiling for chatty libraries (SQLAlchemy, werkzeug, huey, uvicorn, urllib3, PIL). |
| `LOG_MAX_BYTES` | `10485760` | Rotate once a file exceeds this size. |
| `LOG_BACKUP_COUNT` | `10` | Rotated files to keep (`web.log.1` … `web.log.10`). |
| `LOG_TO_FILE` | `1` | Set to `0` for console-only (containers that collect stdout). |

`COLLAB_LOG_LEVEL` still overrides `LOG_LEVEL` in the collab process only. If
`LOG_DIR` cannot be created the process logs a warning and continues with
console output rather than refusing to start.

These are the *diagnostic* logs of the server itself. They are distinct from the
three per-run artefacts a test produces (`Console.log`, `jdgrslt.log`,
`output.csv` under the workspace `log/<test id>/` directory), from the live task
event stream, and from the lanmatrix audit trail.

## Register `.sil` models (admin)

> **Since 2.12.0** administration lives inside lanmatrix. Log in as a **System
> Administrator** and open **管理台 → 模型管理** (`/lanmatrix/admin`). No
> `ADMIN_TOKEN` is required — authority comes from the account. The historic
> token-gated `/admin` page now redirects there. The description below is kept
> for context.

The plant model is a shared **server-side** asset referenced by path — it is not
uploaded. On the **管理台 → 模型管理** tab, add the absolute server path(s) of your
`.sil` file(s), each with an optional display name. Register several so testers
can choose which model to run against.

Each registered model shows a *present / missing* status reflecting whether the
file currently exists on the server. A demo model lives at `samples/model.sil`.

## Submitting tests (browser)

> **Since 2.12.0** submission is **per-project** and **members only**. Open a
> project and go to **上传任务** (`/lanmatrix/projects/<id>/tasks`). The submitter
> is taken from your logged-in account (no free-text name), and only members of
> the project may upload / run / download its tasks. The flow below is otherwise
> unchanged.

1. Open the project's **上传任务** page.
2. Pick a **Plant model (.sil)** from the registered list.
3. Under **Test-case folder**, select the folder that holds your test cases.
4. Optionally attach the library folders the judges import from:
   - **lib folder** — your `..\..\Lib` folder.
   - **stdlib folder** — your `02_Config\Library` folder (which contains
     `Lib`, `LibValue`, `StdLib`, `SystemVariable`).

   Their contents are used to inline (replace) each judge's local imports into a
   self-contained script server-side. **Nested sub-folders are searched
   recursively**, so a flat `from Common_Constant import *` resolves even when
   the module lives in `Library\Lib\`. If a judge imports a module that was not
   found in the uploaded folders, the submit result lists it as an "unresolved"
   note so you know which folder to add.
5. The page lists the discovered test ids (folders containing a `judge.py`).
   Tick the ones you want and click **Add selected to queue**.
6. The browser uploads the selected test cases plus the lib/stdlib folders; the
   server bundles each `judge.py`, runs it against the chosen model, and streams
   the log to **Tasks & history**.

Only the ticked test cases (plus lib/stdlib and sibling non-test-case files) are
uploaded; unticked test cases are left out.

Your selection (folders, model, ticked ids) is **remembered if you navigate to
another page and back** — the chosen files are stashed in the browser
(IndexedDB) and restored automatically, so you don't have to re-pick them. Click
**Start over** to clear it.

### Managing tasks (Tasks & history)

The task list supports **filtering** (status / submitter / free text) and
**sorting** (click any column header). Tick the checkboxes to select tasks, then
**Download selected reports** (returns one combined zip) or **Cancel selected**
(removes queued tasks instantly and stops running ones).

### Try the sample

Register `samples/model.sil` as a model (Admin), then on the home page select it,
choose the `samples/` folder, and tick `TC_SMOKE`.

## Bootstrap (optional)

The UI ships with a self-contained stylesheet
(`app/static/css/design-system.css`) and is fully usable offline as-is.

## API

The active product API is under **`/api/v1`**. Project-owned resources are
always addressed through `/projects/<id>/...` so authentication and project
RBAC are enforced by the same route boundary used by the UI. The former
top-level `/api/tasks`, `/api/models`, `/api/licenses` and
`/api/admin/*` compatibility surface has been retired.

Representative endpoints:

| Method | Path | Purpose |
|-------|------|---------|
| GET | `/api/v1/projects/<id>/tasks` | List project tasks |
| POST | `/api/v1/projects/<id>/tasks/upload-tree` | Upload a test-case tree |
| POST | `/api/v1/projects/<id>/tasks/run-selected` | Queue selected test ids |
| GET | `/api/v1/projects/<id>/tasks/<key>/detail` | Task detail + events |
| GET | `/api/v1/projects/<id>/tasks/<key>/stream` | SSE live log/progress |
| POST | `/api/v1/projects/<id>/tasks/<key>/cancel` | Cancel a project task |
| DELETE | `/api/v1/projects/<id>/tasks/<key>` | Delete a project task |
| GET | `/api/v1/projects/<id>/tasks/<key>/download` | Download one report |
| GET | `/api/v1/projects/<id>/tasks/download_batch` | Download selected reports |
| GET | `/api/v1/projects/<id>/models` | List project models |
| POST | `/api/v1/projects/<id>/models` | Register a project `.sil` path |
| POST | `/api/v1/projects/<id>/models/upload-jobs` | Accept a model bundle for background processing (202, `model.manage`) |
| GET | `/api/v1/projects/<id>/models/upload-jobs` | Active and recent project uploads (`model.manage`) |
| GET | `/api/v1/projects/<id>/models/upload-jobs/<job_id>` | Inspect an upload receipt (`model.manage`) |
| POST | `/api/v1/projects/<id>/models/upload` | Legacy synchronous model bundle upload (201 on success) |
| GET/POST | `/api/v1/admin/license` | Read/change concurrency limit |
| GET | `/api/v1/admin/tasks` | System-admin cross-project task view |
| GET | `/api/v1/projects/<id>/exemptions` | 項目作成=不要 sign-off queue |
| POST | `/api/v1/projects/<id>/items/<uuid>/exemption` | Decide one 不要 claim |

In **Model Management**, keep the tab open only while the DLL/SBS/PDB files
are transferring. Once the page confirms receipt, you may leave or close it;
the Silver worker builds (or binds an uploaded) `.sil` independently. Return to
the same project to see queued, running, succeeded, or failed uploads. Expand a
task for its stage, files, and failure guidance. Only a successful, completed
build registers a runnable model. A failed upload leaves the previous model
intact; correct the cause and submit again. A deployment upgrade must run the
normal bootstrap migration (`0010_model_upload_jobs`) and the Silver worker.
If Web and worker run separately, both need access to the same upload and model
storage. Queued inputs survive a worker restart and interrupted builds restart
from the saved original files (up to three attempts).

## Tests

```bash
pytest -n auto               # full suite in parallel (needs the deps installed)
python -m unittest tests.test_bundler   # judge bundler only (pure stdlib)
python tests/test_silver_pool.py        # instance-pool logic (pure stdlib)
```

The PostgreSQL tests use `TEST_DATABASE_URL` only (never `DATABASE_URL` or
`.env`) and empty that database before each test, so its name must end with
`_test`. With `-n`, each worker uses its own database derived from that name
(`silvetestapp_test` -> `silvetestapp_gw0_test`, ...), created on demand, so
the configured user needs the `CREATEDB` privilege.

`tests/test_silver_pool.py` verifies the pre-warmed pool (pre-warm, reuse,
concurrency cap, runtime resize, cancel/poison→replace, shutdown) with a
lightweight fake driver, so it runs without Flask or a real Silver install.

## Release notes

### 2.13.0
- **模板字段与 Test-Matrix 列对齐，移除兼容映射.** `TEMPLATE_FIELDS` 现按
  `matrix_excel.SUMMARY_COLUMNS` 顺序 1:1 镜像（仅排除工作簿计算列 `test_id`/`log`），
  补齐了此前缺失的 `test_name`（测试名）、`priority`（优先度，单选）、`result`（结果，
  单选，默认 Not Tested）、`remark`（备考），`exec_date`（实施日）改为 `date` 类型。
  `testmatrix_bridge.TM_TO_LM` 随之从「补丁式重映射（test_name→title、remark→comment）」
  简化为纯恒等映射；`priority`/`result` 仍透明落到首类列。**注意**：仅新建项目会 seed
  出新字段，存量项目无自动迁移。
- **关闭应用时优雅关停 Silver，且不再改写并发配置.** 组合启动器 `run.py` 先写入独立的
  transient `license_draining` 状态阻止新运行，再请求 worker 自行退出（Windows 上是
  `CTRL_BREAK_EVENT`，worker 在独立进程组中启动；POSIX 上是 `SIGTERM`），worker 退出时
  释放所有池实例（含正在运行的）及其 license，最多等待 60 秒后才强制结束。worker 和
  它启动的 Silver 进程都在 Windows kill-on-close Job Object 中：worker 或启动器即使被
  强杀，内核也会结束其 Silver 子进程，不再遗留占用 license 的进程。管理员设置的
  `license_limit` 始终保持原值，下一次 bootstrap 会清除遗留 drain 状态。机器级
  `SILVER_KILL_ON_EXIT` 默认关闭，仅建议在专用 Silver 主机上作为显式 emergency
  fallback 开启。
- **步骤明细：入力値/期待値信号与手順列联动.** 步骤编辑器新增「添加信号 / 添加步骤」
  按钮；新增或重命名信号时，手順（步骤）表的对应列（`入力: <名>` / `期待: <名>`）会
  即时增列并重渲染，保持入力/期待与手順列的映射关系。
- **导入失败不再关闭对话框，按原因归类罗列每一行.** Test-Matrix 导入出现失败行时，
  对话框保持打开，在结果区**按相同原因归类**列出每行的 **行号 + case_id + 消息**，并给出
  一行「失败原因归类」汇总，方便一眼看出共同的失败原因。
- **項目作成=不要 需经审批才退出统计口径，仪表盘单独计数.** 以前 `項目作成` 只是一列
  自由文本，没有任何代码消费它：填「不要」的用例既没有地方审批，也永远挂在「未实施」
  里，让进度数字长期失真。现在它是一条**需要签核的免测声明**：
  - **待审批（pending）是推导出来的**，不存库。只要单元格是「不要」且没有针对该值的
    决定，这一行就在队列里——协同编辑、Excel 导入、API 三条写入路径都无法绕过（漏掉
    入队的那一条就是会漏人的那一条）。
  - **只有审批通过才结案.** 未审批的仍计入「要实施」，并在仪表盘单列「不要待审批」，
    避免任何人靠改两个字给自己减工作量。驳回则留在计划内。通过后不是「消失」，
    而是带着 `Untestable` 判定进入已实施——见下方口径说明。
  - **审批人沿用测试判定的路由**：行内指定 → テスト区分 规则 → 项目默认 → 项目负责人，
    权限同为 `item.review`（project_admin / reviewer）。通过与驳回**都必须填理由**。
  - **决定与声明绑定.** 决定记录当时的 `項目作成` 值；把单元格改成别的值，该决定即
    休眠（行回到计划内），不会被挪用为对另一句话的背书。
  - **已跑出结果的行以判定为准.** 即使免测已通过，只要该用例真的执行过，就按其判定
    计数，不会丢掉真实证据。
  - **并入「待我审核」队列，不再单开标签页.** 「不要」问的是和判定审核同一个问题——
    「这条用例可以算作永远不会做的工作吗？」——分成两个 tab 只是把我们内部用了两组
    字段存储这件事暴露给了审批人。队列里它显示成一条 `Untestable` 待审判定，并标注
    `項目作成=不要` 以便辨别来源；通过 / 驳回按钮照旧，客户端按 `kind` 分派到对应端点。
  - **审批通过自动回环判定.** 通过即写入 `結果=Untestable`、実施日、実施者（审批人），
    并补 バージョン（行内已有则不覆盖），同时追加一条 `TestRunRecord`，因此这些用例
    会出现在**版本汇总图与燃起图**里。两条硬规则：
    - **真实证据优先**——行上已有 PASS/FAIL 则不覆盖，绝不为了满足流程状态而抹掉真跑过的结果；
    - **必须走协同写回**（`writeback.apply_server_fields`），直接赋值会被编辑器下一次
      flush 冲掉。
    合成记录的 `task_key` 为 `exemption:<uuid>`：可识别、幂等（重复通过不会产生第二条）、
    可撤销（撤销只删这一条，真实运行历史不动）。
  - **口径变化.** 通过的「不要」现在算作**已实施-Untestable（在分母内）**，而不再是
    「対象外（移出分母）」。仪表盘第 7 格因此改为「不要（Untestable）」并读 `exempt_approved`；
    `exempt_out_of_scope` 保留但正常情况恒为 0，仅作**泄漏检测**（非 0 = 有行通过了审批
    但判定没写回）。未审批的仍计入「要实施」，环图仍用 `exempt_pending_not_run` 切分。
  - **不支持批量通过.** 两个方向都必须填理由，与 `Untestable` 判定既有的规则一致
    （`needs_note` 的行本来就不可批量通过）。项目级批量端点仍保留。
  - **徽标与 KPI 只数「指派给我的」**（`/me/reviews` 的 `queue_counts`，两个队列相加）。
    用项目级总数去填一个写着「待批」的格子，会让手上没活的人看到几十条待办，而且这个
    数字无论他签核多少都不会下降。
  - **指派通知直接链到审批队列**而不是矩阵单行——通过 / 驳回 按钮只存在于队列页，
    链到没法响应通知的界面等于死路。审批结果通知仍链回申请人自己的用例行。
  - 入口：项目 `GET/POST /api/v1/projects/<id>/exemptions`，工作台
    `GET /api/v1/me/reviews`（页面 `/lanmatrix/home?view=reviews`）。
- **修复 VHILS Excel「-」占位导致的解析/校验失败.** 当 項目作成=不要 时，実施日 /
  実施者 等单元格填 `-`（含全角/长音等变体）；导入时这些纯占位符统一按空值处理，
  不再触发日期/字段的「格式不正确」。
- **导入网格改为按テスト区分分页.** 仍保持单表形态，但不再按固定行数分页，而是把
  「テスト区分一致」的行归为同一页；翻页按钮在相邻区分之间跳转，并显示当前区分与行数。
- **新增 Ctrl+S / ⌘S 强制保存并同步.** 提交正在编辑的单元格（触发保存），等待在途
  PATCH 完成后重新加载，把其他人的最新修改一并拉取刷新。

### 2.12.0
- **管理台并入 lanmatrix，System Administrator 登录即用，彻底告别 `ADMIN_TOKEN`.**
  以系统管理员账户登录后，导航栏出现 **管理台**（`/lanmatrix/admin`）。旧的
  `/admin`、`/`（提交页）、`/tasks`（历史）路由改为 **302 重定向** 到 lanmatrix，
  既保留旧书签又堵住「任意登录用户可见全部任务」的越权。管理台含四个标签：
  - **账号管理**：以账号方式管理 Submitter/管理员（新建、改名/邮箱/密码、启用/禁用、
    授予/撤销系统管理员、删除）。内置守卫：不能停用/降级/删除**最后一名启用的系统
    管理员**，不能删除当前登录账户。
  - **模型管理**：注册/删除服务器端 `.sil` 模型（按路径打开，不上传文件）。
  - **授权 / 并发**：查看并设置并发上限。
  - **任务管理**：查看**所有项目**及历史遗留（未归属项目，`project_id` 为空）的任务，
    可取消/删除。
- **每个项目独立的「上传任务」页，只有项目成员可上传 / 运行 / 下载.** 任务
  （`tasks` 表）新增 `project_id`、`submitter_id`，归属到 lanmatrix 项目与账户。
  项目页新增 **上传任务**（`/lanmatrix/projects/<id>/tasks`），**完整覆盖原独立页面
  的全部能力**：浏览器内扫描测试用例文件夹、勾选 test id 提交（提交者取自登录账户）、
  任务列表经 **SSE** 实时刷新进度、支持取消/下载/删除；点击任务打开**详情弹窗** ——
  概览、**实时日志**（log/warning/error/progress/status/result 流，可自动滚动）、
  **判定结果查看**（jdgrslt.log，高亮失败步骤、可「仅显示失败步骤」、可刷新）。
  非成员访问只读拦截并提示。
- **项目成员管理.** 项目页新增 **成员管理**（`/lanmatrix/projects/<id>/members`）：
  搜索账户添加成员、调整角色（project_admin/editor/reviewer/reader）、移除成员；
  守卫「至少保留一名项目管理员」。RBAC：任一成员可 view/upload/cancel/download，
  仅 project_admin 可 delete；系统管理员全局放行。
- **接口**（均 session + CSRF，服务端 RBAC）：
  `GET/POST/PATCH/DELETE /projects/<id>/members[...]`、
  `GET /projects/<id>/members/candidates`、
  `GET /projects/<id>/tasks`、`POST /projects/<id>/tasks/upload-tree`、
  `GET /projects/<id>/tasks/<key>[/detail|/stream|/jdgrslt|/download]`、
  `POST /projects/<id>/tasks/<key>/cancel`、`DELETE /projects/<id>/tasks/<key>`；
  管理台 `GET/POST/PATCH/DELETE /admin/users[...]`、
  `/admin/license`、`/admin/tasks[/<key>/cancel]`（均 `system_admin` 强校验）。

### 2.11.0
- **无需 SQL 的可视化增删改查（数据库管理页新增「表管理」标签）.** 管理员进入
  `/lanmatrix/admin/db` 后，页面顶部提供「表管理 / SQL 控制台」两个标签：
  - **表管理**：左侧列出所有可管理的物理表（`app_settings`、`tasks`、`task_events`、
    `lm_*`、`kv`、`schedule`、`task` 等，含估计行数），点击即分页浏览该表数据。
  - **表格浏览**：分页（默认 50 行 / 页，最大 500）、点列头**排序**、显示主键列标记。
  - **表单增删改**：「新增行」弹出按列生成的表单（自增/默认值列标记为可选、布尔列识别
    `true/1/是/y` 等、空值按类型转为 `NULL` 或保留空串）；每行「编辑 / 删除」按主键定位。
  - **安全**：表名、列名一律基于**实时目录内省白名单**校验后再加引号拼接，所有取值以
    **绑定参数**传入，杜绝注入。**无主键的表（如 `kv`/`schedule`/`task`）仅支持浏览，
    表单编辑/删除不可用**——请改用 SQL 控制台。
  - **接口**（均 `system_admin` 服务端强校验）：`GET /admin/db/tables`、
    `GET /admin/db/tables/<table>/schema`、`GET /admin/db/tables/<table>/rows`、
    `POST /admin/db/tables/<table>/rows`、`PATCH /admin/db/tables/<table>/rows`、
    `DELETE /admin/db/tables/<table>/rows`。

### 2.10.1
- **修复：修改 `.env` 的 `LM_ADMIN_PASSWORD` 后管理员登录仍报「用户名或密码错误」.**
  过去引导管理员只在首次启动、且库中无管理员时创建一次，之后再改 `.env` 密码不生效。
  现在启动时会**对账**：只要设置了 `LM_ADMIN_PASSWORD`，每次启动都会把引导管理员
  （按 `LM_ADMIN_USER` 匹配，找不到则取任一系统管理员）的密码重设为该值，并清除锁定/
  禁用状态、置为 `active`；留空则永不覆盖已有密码。**改完 `.env` 重启应用即可恢复登录。**

### 2.10.0
- **系统管理员 PostgreSQL 管理页面.** 以管理员（`is_system_admin`）登录后，导航栏出现
  「数据库管理」入口（`/lanmatrix/admin/db`，非管理员访问自动跳回项目页）：
  - **连接概览**：后端/数据库名/连接用户/服务器地址端口/数据库大小/版本/服务器时间。
  - **数据表统计**：各用户表的模式、表名、估计行数、占用空间（按大小降序），一键「预览」
    前 100 行。
  - **SQL 控制台**：默认**只读模式**——仅允许 `SELECT/WITH/SHOW/EXPLAIN/TABLE/VALUES`，
    且在事务内执行后**回滚**，双重保险防止误写；关闭只读开关后为写模式，语句在独立事务中
    **提交**（前端二次确认 + 醒目告警）。结果最多 500 行、值做 JSON 安全转换、显示耗时。
  - **接口**（均 `system_admin` 服务端强校验）：`GET /api/v1/admin/db/overview`、
    `POST /api/v1/admin/db/query`（`{sql, read_only}`）。

### 2.9.0
- **Excel 级行操作（结构化矩阵，无需第三方电子表格引擎）.** 编辑器表格新增：
  - **多选**：行首复选框 + 表头全选；`Shift` 连选区间，点行号也可切换选中。
  - **指定位置插入行**：工具栏「上方插入 / 下方插入」，或右键菜单「在上方/下方插入行」，
    在所选（或右键指向）行的相邻位置插入空白草稿行。后端 `create_item` 支持 `anchor_id` +
    `place`（above/below），并对后续行 `row_order` 让位。
  - **复制多行 / 删除多行**：`POST /items/bulk-duplicate`、`POST /items/bulk-delete`，
    复制的副本按原顺序插入所选区块下方（复用单行校验/审计/`case_id` 去重）。
  - **上移 / 下移**：`POST /items/move`（整块移动并把 `row_order` 归一化为 1..N）。
  - **右键上下文菜单**：插入/复制/删除/上移/下移一站式操作；表格保留 `LMUniver.mount`
    钩子，未来可无缝切换到 Univer 引擎而不改数据契约。

### 2.8.0
- **全面 PostgreSQL（移除 SQLite）.** 平台数据库与后台任务队列现均只用 PostgreSQL：
  - **应用数据库**：`Config` 的 DB 段改为 PostgreSQL-only，`DATABASE_URL`（标准
    SQLAlchemy DSN，默认 `postgresql+psycopg2://postgres:postgres@localhost:5432/silvetestapp`）；
    删除 SQLite 分支、`DB_PATH`、WAL 连接参数与 `extensions.py` 里的 SQLite PRAGMA 监听器。
  - **任务队列**：`SqliteHuey` → `huey.contrib.sql_huey.SqlHuey`（peewee，PostgreSQL），
    与应用数据同库、无需 Redis/RabbitMQ 也无本地 SQLite 文件；测试/`HUEY_IMMEDIATE=1`
    时用内存队列（`MemoryHuey`）同步执行。可用 `HUEY_DATABASE_URL` 单独指定队列库。
  - **依赖**：新增必装 `psycopg2-binary`、`peewee`。
  - **备份/恢复**：`scripts/lm_backup.py` / `lm_restore.py` 移除 SQLite 分支，仅 `pg_dump` /
    `pg_restore`。
  - **测试**：`conftest.py` 改用 `TEST_DATABASE_URL`/`DATABASE_URL`（PostgreSQL），每例
    `drop_all`+建表隔离。
- **局域网用户自助注册.** 登录页新增「注册新账号」：
  - 新接口 `POST /api/v1/auth/register`（CSRF 豁免、纳入登录闸门白名单）与页面
    `/lanmatrix/register`。
  - 校验用户名白名单（`LM_USERNAME_PATTERN`）、密码最小长度（`LM_PASSWORD_MIN_LEN`）、
    用户名唯一性；新账号非管理员且无任何项目权限，需管理员分配角色后才能看到项目。
  - `LM_REGISTRATION_DEFAULT_STATUS=active` 时注册即登录；设为 `disabled` 则进入
    待审核状态，由管理员激活后方可登录。`LM_ALLOW_REGISTRATION=0` 可整体关闭。

### 2.7.5
- **将 LAN 测试平台从独立子包合并进 Silver 测试平台的常规分层.** 原先自成一体的
  `app/lanmatrix/` 被彻底拆解并入平台自身的代码分层，不再是“另一个项目”：
  - **模型** 迁移至 `app/models/lanmatrix.py`，并通过 `app/models/__init__.py`
    统一注册到平台唯一的 `db` 元数据（由主 `db.create_all()` 建表）。
  - **路由** 迁移至 `app/routes/lanmatrix_api.py`（`/api/v1`）与
    `app/routes/lanmatrix_pages.py`（`/lanmatrix`），蓝图名保持
    `lanmatrix_api` / `lanmatrix_pages` 不变。
  - **业务逻辑** 迁移至 `app/services/lanmatrix/` 子包（service / excel_service /
    testmatrix_bridge / audit / batch / validation / fields / repository /
    security / permissions / excel_io）。
  - **应用工厂** 直接注册上述蓝图，并将建表迁移（`lm_projects` 字段）与
    管理员种子（`_seed_lanmatrix_admin`）折叠进 `create_app`，删除旧的
    `lanmatrix.register()` 入口。
  - 模板 `app/templates/lanmatrix/*` 与静态资源 `app/static/js/lanmatrix/*`、
    `app/static/css/lanmatrix.css` 为命名空间资产，位置不变。
  - 旧 `app/lanmatrix/` 目录已删除；`url_for`、鉴权白名单、前端 API 路径均无变化。

### 2.7.4
- **精简默认字段、支持删除行、单元格按字段类型渲染编辑器.**
  - **默认字段只保留测试平台模板字段.** 新建项目仅初始化 17 个测试平台字段
    （`category`/`category_name`/`viewpoint`/`test_no`/`purpose`/`environment`/
    `env_version`/`data_flash`/`parameter`/`description`/`item_created`/`exec_date`/
    `executor`/`version_label`/`traceability_id`/`upper_req_id`/`steps`），不再额外
    植入旧的系统字段。`case_id`/`version`/`updated_at` 等内部列仍在行模型上透明工作
    （`case_id` 仍自动生成并保证唯一，用于行标识与去重）。
  - **支持删除行.** 表格每行「操作」列新增「删除行」按钮，确认后软删除该行并刷新
    （复用已有 `DELETE /projects/{id}/items/{item_id}`）。
  - **单元格按字段类型渲染对应编辑器.** 修复「设为单选型却无法选择」：`single_select`
    渲染下拉框（含空选项，选项取字段配置的 options），`multi_select` 渲染多选框，
    `boolean` 渲染是/否下拉，`date`/`datetime` 渲染日期选择器，其余类型仍为可编辑文本；
    修改即经乐观锁保存，服务端按数据类型强制校验/归一。未配置选项的单选字段回退为文本
    输入，避免无从填写。

### 2.7.3
- **合并 Test Matrix 与 Matrix Editor 为单一「Test Matrix」编辑平台，并移除「系统字段」概念.**
  - **删除独立的 Test Matrix 功能.** 移除旧版固定表结构的 Test Matrix 页面、蓝图、服务与
    模型（`routes/matrix_routes.py`、`services/matrix_service.py`、`models/test_matrix.py`
    及其模板/静态脚本），导航栏不再有两个入口——全站统一经 Matrix Editor 登录并进入，
    菜单项更名为「Test Matrix」。日文 Excel 导入/导出能力已由 `lanmatrix` 的
    `testmatrix_bridge` 承接（复用保留的 `services/matrix_excel.py` 编解码器），
    因此合并后功能不缺失。
  - **移除「系统字段」限制，所有字段均可修改/删除.** 新建项目的默认字段不再标记为系统字段
    （`is_system` 恒为 `False`）；字段配置页对每个字段都提供「编辑 / 启用停用 / 删除」，
    并允许修改数据类型（`data_type`）。`field_key` 仍不可变（它是存储/列路由标识），
    其余属性均可编辑。删除任一字段都会同步清理各测试项中的对应数据。
    列存字段（如 `case_id`/`title`）的底层列存储保持透明，改名或删除均安全。

### 2.7.2
- **图形化步骤明细编辑器 + 日文测试平台导入/导出.**
  - **每个测试项可图形化编辑步骤.** 表格每行新增「步骤明细」按钮，弹出可视化编辑器
    分三段维护 `steps` JSON：输入信号 `input_signals`、期望信号 `expected_signals`
    （名称/路径，可增删），以及步骤表 `steps`（手順番号/目的/操作/サブルーチン/引数/
    各输入·期望列/確認タイミング，可增删行；信号增减时步骤列自动同步）。保存时序列化为
    JSON 并经乐观锁 `PATCH` 写入该行 `steps` 字段，与 Test Matrix 步骤结构完全一致。
    （`app/static/js/lanmatrix/steps_editor.js`）
  - **按日文表头导入测试平台.** 导入对话框新增「格式」选择：`测试平台 (日文 VHILS 表头)`
    直接解析 `VHILS1_RWS_MCU_Qualification_Test_SYS.xlsx` 的汇总表与各分区明细表，
    按列映射到编辑器字段（`テスト名`→标题、`備考`→备注、`優先度` 高/中/低→High/Medium/Low、
    `結果` OK/NG→Pass/Fail，`手順` 明细→`steps` JSON），以 `case_id=前缀+区分+番号`
    做 upsert。`POST /projects/{id}/testmatrix/import`。
  - **导出为日文测试平台.** 「导出测试平台(日文)」按字段反向映射重建与源文件字节兼容的
    工作簿（汇总 `DB` 表 + 每分区明细表）；导入时捕获的 `id_prefix`/汇总表名存于项目
    （新增 `lm_projects.tm_id_prefix`/`tm_summary_sheet`，含幂等 `ALTER TABLE` 迁移）
    以保证往返一致。`GET /projects/{id}/testmatrix/export`。
  - 新增纯映射单元测试（导入/导出/枚举翻译/case_id/步骤解析）；已用真实工作簿验证
    导入→导出→再导入无损往返（6 项、含步骤，重建为 4 sheet）。

### 2.7.1
- **Matrix Editor fixes + Test-Matrix merge.**
  - **新增行不再报"输入数据校验失败".** 新增行现在创建一条*草稿行*：服务端自动
    生成 `case_id`、套用字段默认值，必填项可留空后在表格内逐格补全（`draft`
    模式跳过必填校验，但仍校验已填值的类型/范围/枚举）。同时修复清空 NOT NULL
    文本单元格会违反约束的隐患（`None`→`""`）。
  - **字段可修改与删除.** 字段配置页新增「编辑」（改显示名/选项/必填/提示）与
    「删除」（自定义字段，删除同时清除各测试项中该字段数据）；系统字段仍受保护。
    新增 `DELETE /projects/{id}/fields/{fid}` 接口。
  - **以 Test Matrix 字段为基础.** 每个新项目默认播种 Test Matrix 汇总表列
    （测试区分/观点/番号/目的/环境/实施者/追溯ID/上位要求ID… 及 `steps` 步骤明细
    JSON 字段），存于 `custom_values`，可按项目改名/增减/设为必填。
  - **全站统一登录.** 新增全局登录闸门：整站（原上传执行界面、Test Matrix 页面及
    其 API）统一走 Matrix Editor 登录，未登录页面 302 跳转 `/lanmatrix/login`
    （带 `next`），未登录 API 返回 401 JSON。可用 `GLOBAL_LOGIN_REQUIRED=0`
    关闭。导航栏新增「退出登录」。

### 2.7.0
- **LAN Test Matrix — offline online-editing platform.** New *additive*
  subpackage (`app/lanmatrix/`) adds a spreadsheet-style, fully-offline,
  LAN-deployable test-matrix editor at **`/lanmatrix`** (nav: *Matrix Editor*),
  built to `lan_test_matrix_prd.md`. Stack: **Univer Sheets (optional local
  drop-in) + openpyxl + PostgreSQL** — no commercial-license grid, no CDN. The
  original upload/execute flow and the 2.6.x Test Matrix feature are unchanged.
  - **Dynamic rows & columns**: per-project custom fields (13 data types) stored
    in a portable JSONB column; 16 built-in system fields.
  - **Cell restrictions, hints & comments**: required/range/pattern/enum/unique,
    CAN std/ext ID and timeout ranges, per-cell comments.
  - **Batch search/replace with preview & undo**: 11 operations, whole-batch
    transaction, audited, one-click undo.
  - **Excel import/export**: downloadable template, import **preview + error
    report** then transactional commit (insert/upsert/update/replace modes),
    formula-injection–safe export.
  - **RBAC, audit, optimistic locking, backup/restore**: 5 roles enforced
    server-side; full audit trail with secret redaction; `version`-based
    conflict detection (HTTP 409); `scripts/lm_backup.py` / `lm_restore.py` for
    PostgreSQL **and** SQLite.
  - **API** `/api/v1` with a unified response envelope + double-submit CSRF and
    HttpOnly/SameSite sessions. Bootstrap admin seeded on first boot
    (`LM_ADMIN_USER` / `LM_ADMIN_PASSWORD`). 51 new unit tests. Full reference:
    `docs/LAN_TEST_MATRIX.md`.

### 2.6.1
- **Test Matrix: blank projects + import fix.** You can now **create an empty
  project first** (`POST /api/matrices`) and then **import an Excel workbook into
  it** (`POST /api/matrices/<key>/import`, replace or append), in addition to the
  one-step "import as a new project". Also fixed a parse failure on upload
  (`'SpooledTemporaryFile' object has no attribute 'seekable'`) by buffering
  non-seekable upload streams before opening the workbook.

### 2.6.0
- **Test Matrix (Excel import / export).** New *additive* feature: import an
  Excel test-requirement workbook (e.g. `VHILS1_RWS_MCU_Qualification_Test_SYS.xlsx`)
  into a database-backed **test summary table** + **test items** (with procedure
  steps and input/expected signal headers), and export the **identical Excel
  layout** back out (round-trip lossless). New models `TestMatrix` / `TestItem`
  (tables `test_matrices`, `test_matrix_items`, auto-created on startup), a
  Flask-independent Excel codec (`app/services/matrix_excel.py`), the
  `/api/matrices` REST blueprint, `/matrices` pages, and a **Test Matrix** nav
  link. The existing upload/execute flow is unchanged. See `docs/TEST_MATRIX.md`.

### 2.5.0
- **Pre-warmed Silver instance pool.** The worker now launches `LICENSE_LIMIT`
  Silver instances at start-up and reuses them for every test instead of
  spawning a Silver process per run — faster job start-up and immediate license
  pre-emption. New config: `SILVER_POOL_ENABLED`, `SILVER_POOL_PREWARM`,
  `SILVER_POOL_RECONCILE_SECONDS`, `POOL_DIR`. The pool auto-resizes to the
  live license limit; the admin `in-use` figure now counts *busy* pooled
  instances. Set `SILVER_POOL_ENABLED=0` to keep the previous behaviour.
