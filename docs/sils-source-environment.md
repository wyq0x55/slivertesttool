# Project Source Code & Test Environment Storage

Silver projects store versioned source-code and SILS test-harness snapshots under `SOURCE_DIR/p<project_id>/<storage_key>/` (defaulting to `WORKSPACE_DIR/project_sources`), tracked in the `lm_project_sources` PostgreSQL table.

## Workspace Boundary Categories

| Kind | Default `editable` | Purpose |
|---|---|---|
| `product_src` | `false` (read-only baseline) | Target product/ECU source code under test. Never edited during test-harness adaptation. |
| `test_env` | `true` (editable harness) | SILS adaptation layer (`overwrite/`, `*.sbs`, build scripts, test hooks/shims) iterated alongside models. |
| `specifications` | `false` (read-only oracle) | Design specifications, CAN/IO sheets, and requirement documents used as independent test oracles. |
| `workspace` | `true` (editable bundle) | Combined project workspace package when product source and test harness ship together. |

Each `(project_id, kind)` stream keeps monotonic `revision` integers (`r1`, `r2`, ...), SHA-256 checksums on the stored `.zip` archive, automatic `parent_id` chaining from the active revision, and a partial unique index (`uq_project_source_active_kind`) guaranteeing at most one active snapshot per category.

## Permissions & Lifecycle

- `source.view` (`project_admin`, `editor`, `reviewer`, `reader`): list revisions, inspect manifest summaries, browse directories, read bounded file slices (UTF-8 / CP932), search filenames or content, and download archives.
- `source.upload` (`project_admin`, `editor`): upload `.zip` archives or multi-file folders, activate a revision, and edit metadata (`name`, `version`, `note`). Blocked with `409 PROJECT_LOCKED` when the project is frozen or archived.
- `source.delete` (`project_admin`): delete a revision from PostgreSQL and remove its on-disk snapshot directory. Hard-deleting a project cleans up its entire source directory.

## HTTP API (`/api/v1/projects/<project_id>/sources`)

- `GET /sources` (`?kind=...&active_only=1`) — list revisions plus `active_by_kind`, `can_upload`, `can_delete`, and `project_editable`.
- `GET /sources/<source_id>` — read one snapshot's metadata and file highlights.
- `POST /sources/upload` — multipart upload via `.zip` (`archive`) or folder (`files` + `paths`), with `kind`, `name`, `version`, `note`, `activate`, `parent_id`, `folder_name`.
- `PATCH /sources/<source_id>` — update `name`, `version`, and `note`.
- `POST /sources/<source_id>/activate` — switch active revision for its category.
- `DELETE /sources/<source_id>` — delete revision and clean up files on disk.
- `GET /sources/<source_id>/download` — download the stored `.zip` archive.
- `GET /sources/<source_id>/tree?path=...` — browse directory entries safely inside the extracted tree.
- `GET /sources/<source_id>/file?path=...&start_line=1&end_line=400` — read bounded line ranges with UTF-8/CP932 decoding and binary detection.
- `GET /sources/<source_id>/search?q=...&mode=content|name&glob=...&limit=100` — search bounded text lines or file paths.

## Web UI & `silver-cli` Agent Round-Trip

In the Web UI, Silver projects expose the **源码与环境** settings tab (`/lanmatrix/projects/<project_id>/sources`). Unit-test projects continue to use `/settings/binding`.

In local Pi + Qwen SILS workflows, agents pull and sync workspace snapshots through `silver-cli`:

```bash
# Pull active snapshots into <dest>/<kind>/ with SHA-256 verification and .silver-workspace.json
silver-cli source pull <PID> --dest ./sils_ws

# Browse or search remotely without downloading everything first
silver-cli source list <PID>
silver-cli source search <PID> <SOURCE_ID> --q SILS_ --glob "*.c"
silver-cli source read <PID> <SOURCE_ID> --path overwrite/sils_hook.c --start-line 1 --end-line 120

# After modifying ./sils_ws/test_env and rebuilding/uploading the model:
silver-cli source upload <PID> --kind test_env --dir ./sils_ws/test_env --version v1.1 --note "Added hook" --confirm
```
