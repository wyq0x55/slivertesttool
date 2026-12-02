"""Test-item (row) service (LAN Test Matrix).

Row query (pagination/sort/filter), single-row CRUD with validation +
optimistic locking + audit, and multi-row (Excel-style) operations.
"""
from __future__ import annotations

import datetime as _dt
import logging
from typing import Any, Optional

_log = logging.getLogger(__name__)

from sqlalchemy.orm.attributes import set_committed_value

from ...extensions import db
from ...models import LMUser, Project, TestBook, TestItemRow
from . import audit, queries, settings, validation
from .errors import ServiceError, VersionConflict
from .fields_service import field_specs, list_fields


def _utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


# --------------------------------------------------------------------------- #
# Items — query
# --------------------------------------------------------------------------- #
def list_items(project_id: int, *, page: int = 1, page_size: Optional[int] = None,
               sort: Optional[str] = None, filters: Optional[list] = None,
               combinator: str = "and", quick: Optional[str] = None,
               sheet: Optional[str] = None,
               book_id: Optional[int] = None) -> dict:
    if page_size is None:
        page_size = settings.PAGE_SIZE
    q = TestItemRow.query.filter(
        TestItemRow.project_id == project_id,
        TestItemRow.deleted_at.is_(None),
    )
    if sheet:
        q = q.filter(TestItemRow.sheet == sheet)
    if book_id not in (None, ""):
        q = q.filter(TestItemRow.book_id == int(book_id))
    clause = queries.build_filter_clause(filters or [], combinator)
    if clause is not None:
        q = q.filter(clause)
    if quick:
        like = f"%{quick}%"
        # ``title``/``comment`` back the unified-protocol test_name/remark fields,
        # so quick-search covers the Test-Matrix vocabulary after the data-layer
        # unification (see ``TestItemRow._FIELD_ALIASES``).
        q = q.filter(db.or_(
            TestItemRow.case_id.ilike(like),
            TestItemRow.title.ilike(like),
            TestItemRow.comment.ilike(like),
            TestItemRow.test_steps.ilike(like),
            TestItemRow.expected_result.ilike(like),
        ))
    total = q.count()
    q = queries.apply_sort(q, sort)
    page = max(1, page)
    page_size = min(max(1, page_size), settings.PAGE_SIZE_MAX)
    items = q.offset((page - 1) * page_size).limit(page_size).all()
    return {
        "items": [it.to_dict() for it in items],
        "page": page, "page_size": page_size, "total": total,
    }


def get_item(project_id: int, item_id: int) -> TestItemRow:
    item = TestItemRow.query.filter_by(
        id=item_id, project_id=project_id, deleted_at=None).first()
    if item is None:
        raise ServiceError("测试项不存在", code="NOT_FOUND")
    return item


# --------------------------------------------------------------------------- #
# Items — mutate (with validation + optimistic lock + audit)
# --------------------------------------------------------------------------- #
def _unique_checker(project_id: int, field_key: str, exclude_id: Optional[int],
                    book_id: Optional[int] = None):
    def check(fkey: str, value: Any) -> bool:
        if fkey != "case_id":
            return True  # only case_id is uniqueness-enforced at DB level in V1
        q = TestItemRow.query.filter_by(
            project_id=project_id, case_id=value, deleted_at=None)
        q = (q.filter(TestItemRow.book_id == book_id)
             if book_id is not None else q.filter(TestItemRow.book_id.is_(None)))
        if exclude_id is not None:
            q = q.filter(TestItemRow.id != exclude_id)
        return q.first() is None
    return check


def _valid_book_id(project_id: int, book_id: Optional[int]) -> Optional[int]:
    if book_id in (None, ""):
        return None
    try:
        wanted = int(book_id)
    except (TypeError, ValueError):
        raise ServiceError("式样书不存在", code="NOT_FOUND")
    if TestBook.query.filter_by(id=wanted, project_id=project_id).first() is None:
        raise ServiceError("式样书不存在", code="NOT_FOUND")
    return wanted


def validate_creation_book_id(project: Project, sheet: str,
                              book_id: Optional[int]) -> Optional[int]:
    if project.project_type == "silver_books":
        if sheet in ("test", "io"):
            if book_id in (None, ""):
                raise ServiceError("请选择式样书", code="VALIDATION_ERROR")
            if isinstance(book_id, bool) or not isinstance(book_id, (int, str)):
                raise ServiceError("式样书不存在", code="NOT_FOUND")
        elif book_id not in (None, ""):
            raise ServiceError("Lib 和 Const 由项目共享，不能指定式样书",
                               code="VALIDATION_ERROR")
    return _valid_book_id(project.id, book_id)


def _valid_creation_book_ids(project: Project, sheet: str,
                             book_ids: set[Optional[int]]) -> set[Optional[int]]:
    """Validate several source rows without one book lookup per row."""
    wanted = {
        None if book_id in (None, "") else int(book_id)
        for book_id in book_ids
    }
    if project.project_type == "silver_books":
        if sheet in ("test", "io") and None in wanted:
            raise ServiceError("请选择式样书", code="VALIDATION_ERROR")
        if sheet not in ("test", "io") and wanted - {None}:
            raise ServiceError("Lib 和 Const 由项目共享，不能指定式样书",
                               code="VALIDATION_ERROR")
    named = wanted - {None}
    existing = {book_id for book_id, in db.session.query(TestBook.id).filter(
        TestBook.project_id == project.id,
        TestBook.id.in_(named),
    )} if named else set()
    if existing != named:
        raise ServiceError("式样书不存在", code="NOT_FOUND")
    return wanted


def _apply_field_defaults(project_id: int, values: dict[str, Any],
                          specs: list, book_id: Optional[int] = None) -> dict[str, Any]:
    """Fill in field ``default_value`` for keys the caller left empty.

    Also auto-generates a unique ``case_id`` when none was supplied, so a user
    can add a blank draft row and fill the cells in afterwards.
    """
    defs = {f.field_key: f for f in list_fields(project_id, active_only=True)}
    for key, fdef in defs.items():
        current = values.get(key)
        empty = current is None or (isinstance(current, str) and current.strip() == "")
        if empty and fdef.default_value not in (None, ""):
            values[key] = fdef.default_value
    case_id = values.get("case_id")
    if not case_id or (isinstance(case_id, str) and not case_id.strip()):
        values["case_id"] = _auto_case_id(project_id, book_id=book_id)
    return values


def _auto_case_id(project_id: int, book_id: Optional[int] = None) -> str:
    base = _dt.datetime.now().strftime("TC_%Y%m%d_%H%M%S")
    candidate, n = base, 1
    while _case_id_exists(project_id, candidate, book_id):
        n += 1
        candidate = f"{base}_{n}"
    return candidate


def _case_id_exists(project_id: int, case_id: str, book_id: Optional[int]) -> bool:
    q = TestItemRow.query.filter_by(
        project_id=project_id, case_id=case_id, deleted_at=None)
    return (q.filter(TestItemRow.book_id == book_id)
            if book_id is not None else q.filter(TestItemRow.book_id.is_(None))
            ).first() is not None


def _allocate_case_ids(project_id: int, count: int,
                       book_id: Optional[int] = None) -> list[str]:
    base = _dt.datetime.now().strftime("TC_%Y%m%d_%H%M%S")
    existing = (
        db.session.query(TestItemRow.case_id)
        .filter(
            TestItemRow.project_id == project_id,
            TestItemRow.deleted_at.is_(None),
            TestItemRow.case_id.like(f"{base}%"),
            (TestItemRow.book_id == book_id)
            if book_id is not None else TestItemRow.book_id.is_(None),
        )
        .all()
    )
    taken = {r[0] for r in existing if r[0]}
    out: list[str] = []
    candidate, n = base, 1
    for _ in range(count):
        while candidate in taken:
            n += 1
            candidate = f"{base}_{n}"
        taken.add(candidate)
        out.append(candidate)
    return out


def _max_row_order(project_id: int) -> int:
    return db.session.query(db.func.max(TestItemRow.row_order)) \
        .filter_by(project_id=project_id).scalar() or 0


def _shift_row_orders(project_id: int, from_order: int, delta: int) -> None:
    """Bump ``row_order`` by ``delta`` for every live row at/after ``from_order``.

    Used to open a gap when inserting rows at a specific position (Excel-style
    "insert above / below") so the new row can take ``from_order``.
    """
    db.session.query(TestItemRow).filter(
        TestItemRow.project_id == project_id,
        TestItemRow.deleted_at.is_(None),
        TestItemRow.row_order >= from_order,
    ).update({TestItemRow.row_order: TestItemRow.row_order + delta},
             synchronize_session=False)


def create_item(user: LMUser, project: Project, values: dict[str, Any],
                *, draft: bool = False, anchor_id: Optional[int] = None,
                place: str = "below", sheet: Optional[str] = None,
                book_id: Optional[int] = None, commit: bool = True) -> TestItemRow:
    from . import fields as fld
    specs = field_specs(project.id)
    values = dict(values or {})
    if book_id is None:
        book_id = values.pop("book_id", None)
    # ``sheet`` is a row attribute (which editor tab the row lives on), not a
    # field value — accept it either as a keyword or inside ``values``.
    row_sheet = (sheet or values.pop("sheet", None) or fld.DEFAULT_SHEET)
    if row_sheet not in fld.SHEETS:
        row_sheet = fld.DEFAULT_SHEET
    book_id = validate_creation_book_id(project, row_sheet, book_id)
    # Only validate/apply fields that belong to this row's sheet, so required
    # fields from other tabs don't block a const/lib row and vice-versa.
    specs = [s for s in specs if getattr(s, "sheet", "test") == row_sheet]
    values = _apply_field_defaults(project.id, values, specs, book_id=book_id)
    coerced, errors = validation.validate_record(
        specs, values,
        unique_checker=lambda k, v: _unique_checker(
            project.id, k, None, book_id=book_id)(k, v),
        enforce_required=not draft)
    if validation.has_blocking(errors):
        raise ServiceError("输入数据校验失败", code="VALIDATION_ERROR",
                           details=[e.to_dict() for e in errors])
    # Positional insert: place the new row above/below an anchor row and shift
    # the following rows down to make room. Without an anchor we append at end.
    target_order = _max_row_order(project.id) + 1
    anchor = None
    if anchor_id is not None:
        anchor = TestItemRow.query.filter_by(
            id=anchor_id, project_id=project.id, deleted_at=None).first()
        if anchor is not None:
            target_order = anchor.row_order + (1 if place == "below" else 0)
            _shift_row_orders(project.id, target_order, 1)
    item = TestItemRow(project_id=project.id, row_order=target_order,
                       sheet=row_sheet, book_id=book_id,
                       created_by=user.id, updated_by=user.id, version=1)
    _apply_values(item, coerced, specs)
    # Inherit the anchor row's テスト区分 (category) for a positional insert, so a
    # blank draft stays in the category group it was inserted into. Without this
    # the row's category is empty and the editor's category pager files it under
    # "未分类" — the row count rises but the row is hidden on a page the user is
    # not viewing. Only fill when the caller left the field empty.
    if anchor is not None:
        for _k in ("category", "category_name"):
            if not values.get(_k) and item.get_field(_k) in (None, ""):
                inherited = anchor.get_field(_k)
                if inherited not in (None, ""):
                    item.set_field(_k, inherited)
    # ``case_id`` is an internal identity column and is no longer surfaced as a
    # seeded field, so it won't be in ``coerced`` / ``specs``; apply the value
    # (auto-generated in ``_apply_field_defaults``) directly to the column.
    if values.get("case_id"):
        item.case_id = values["case_id"]
    db.session.add(item)
    db.session.flush()
    audit.record("item.create", actor_id=user.id, object_type="item",
                 object_id=item.id, project_id=project.id, new_value=item.to_dict())
    if commit:
        db.session.commit()
    return item


def create_items(user: LMUser, project: Project, values: dict[str, Any],
                 *, count: int = 1, draft: bool = False,
                 commit: bool = True, anchor_id: Optional[int] = None,
                 place: str = "below",
                 sheet: Optional[str] = None,
                 book_id: Optional[int] = None) -> list[TestItemRow]:
    """Create ``count`` (1..200) rows at once, optionally above/below ``anchor_id``."""
    if isinstance(count, bool) or (
            isinstance(count, float) and not count.is_integer()):
        raise ServiceError("单次插入行数需在 1–200 之间", code="VALIDATION_ERROR")
    try:
        n_rows = int(count)
    except (TypeError, ValueError):
        raise ServiceError("单次插入行数需在 1–200 之间", code="VALIDATION_ERROR")
    if n_rows < 1 or n_rows > 200:
        raise ServiceError("单次插入行数需在 1–200 之间", code="VALIDATION_ERROR")
    if n_rows == 1:
        return [create_item(
            user, project, values, draft=draft, anchor_id=anchor_id,
            place=place, sheet=sheet, book_id=book_id, commit=commit)]

    from . import fields as fld
    specs = field_specs(project.id)
    raw_input = dict(values or {})
    if book_id is None:
        book_id = raw_input.pop("book_id", None)
    row_sheet = (sheet or raw_input.pop("sheet", None) or fld.DEFAULT_SHEET)
    if row_sheet not in fld.SHEETS:
        row_sheet = fld.DEFAULT_SHEET
    book_id = validate_creation_book_id(project, row_sheet, book_id)
    specs = [s for s in specs if getattr(s, "sheet", "test") == row_sheet]

    defs = {f.field_key: f for f in list_fields(project.id, active_only=True)}
    templated = dict(raw_input)
    for key, fdef in defs.items():
        current = templated.get(key)
        empty = current is None or (isinstance(current, str) and current.strip() == "")
        if empty and fdef.default_value not in (None, ""):
            templated[key] = fdef.default_value

    raw_case_id = raw_input.get("case_id")
    has_explicit_case_id = bool(
        raw_case_id and (not isinstance(raw_case_id, str) or raw_case_id.strip())
    )
    if has_explicit_case_id and not draft:
        raise ServiceError("批量插入多行时不能指定固定 case_id",
                           code="VALIDATION_ERROR")
    case_ids = _allocate_case_ids(project.id, n_rows, book_id=book_id)

    prepared: list[tuple[dict[str, Any], dict[str, Any]]] = []
    seen_case_ids: set[str] = set()
    for idx in range(n_rows):
        row_values = dict(templated)
        row_values["case_id"] = case_ids[idx]

        def _check_unique(fkey: str, val: Any) -> bool:
            if fkey == "case_id" and val in seen_case_ids:
                return False
            return _unique_checker(
                project.id, fkey, None, book_id=book_id)(fkey, val)

        coerced, errors = validation.validate_record(
            specs, row_values,
            unique_checker=_check_unique,
            enforce_required=not draft)
        if validation.has_blocking(errors):
            raise ServiceError("输入数据校验失败", code="VALIDATION_ERROR",
                               details=[e.to_dict() for e in errors])
        seen_case_ids.add(row_values["case_id"])
        prepared.append((row_values, coerced))

    target_order = _max_row_order(project.id) + 1
    anchor = None
    if anchor_id is not None:
        anchor = TestItemRow.query.filter_by(
            id=anchor_id, project_id=project.id, deleted_at=None).first()
        if anchor is not None:
            target_order = anchor.row_order + (1 if place == "below" else 0)
            _shift_row_orders(project.id, target_order, n_rows)

    created_rows: list[TestItemRow] = []
    for idx, (row_values, coerced) in enumerate(prepared):
        item = TestItemRow(
            project_id=project.id,
            row_order=target_order + idx,
            sheet=row_sheet,
            book_id=book_id,
            created_by=user.id,
            updated_by=user.id,
            version=1,
        )
        _apply_values(item, coerced, specs)
        if anchor is not None:
            for _k in ("category", "category_name"):
                if not raw_input.get(_k) and item.get_field(_k) in (None, ""):
                    inherited = anchor.get_field(_k)
                    if inherited not in (None, ""):
                        item.set_field(_k, inherited)
        if row_values.get("case_id"):
            item.case_id = row_values["case_id"]
        db.session.add(item)
        created_rows.append(item)

    db.session.flush()
    for item in created_rows:
        audit.record("item.create", actor_id=user.id, object_type="item",
                     object_id=item.id, project_id=project.id,
                     new_value=item.to_dict())
    if commit:
        db.session.commit()
    return created_rows


# --------------------------------------------------------------------------- #
# Reference-pool entries (const / io "add new" from the step editor)
# --------------------------------------------------------------------------- #
# Managed rows added one-at-a-time from the step editor's reference panel. Each
# sheet has a small uniqueness contract enforced here (the generic custom-field
# ``_unique_checker`` is a no-op for non-``case_id`` keys): the 入出力 pool keeps
# both ``io_name`` and ``io_path`` unique, the const pool keeps ``const_name``
# unique, so a copied ``名称(路径)`` token never resolves ambiguously.
_POOL_SPECS: dict[str, str] = {"io": "IO_FIELDS", "const": "CONST_FIELDS"}
_POOL_UNIQUE: dict[str, tuple[str, ...]] = {
    "io": ("io_name", "io_path"),
    "const": ("const_name",),
}
_POOL_REQUIRED: dict[str, tuple[str, ...]] = {
    "io": ("io_name",),
    "const": ("const_name",),
}
_POOL_LABELS: dict[str, str] = {
    "io_name": "名称", "io_path": "路径", "const_name": "识别子名",
}


def _check_pool_unique(project_id: int, sheet: str, keys: tuple[str, ...],
                       values: dict[str, Any],
                       book_id: Optional[int] = None) -> None:
    query = TestItemRow.query.filter_by(
        project_id=project_id, sheet=sheet, deleted_at=None)
    # The I/O pool is per specification book; const/lib stay project-wide.
    if sheet == "io":
        query = (query.filter(TestItemRow.book_id == book_id)
                 if book_id is not None
                 else query.filter(TestItemRow.book_id.is_(None)))
    rows = query.all()
    for key in keys:
        want = str(values.get(key, "") or "").strip().lower()
        if not want:
            continue
        for row in rows:
            have = str(row.get_field(key) or "").strip().lower()
            if have and have == want:
                label = _POOL_LABELS.get(key, key)
                raise ServiceError(
                    f"{label} 已存在：{values.get(key)}", code="VALIDATION_ERROR")


def add_pool_entry(user: LMUser, project: Project, sheet: str,
                   values: dict[str, Any], *, book_id: Optional[int] = None,
                   commit: bool = True) -> TestItemRow:
    """Create one reference-pool row (``io`` / ``const``).

    Provisions the sheet's field set on demand (so a fresh project renders the
    new columns) and enforces the pool's uniqueness contract before delegating to
    :func:`create_item`.
    """
    from . import fields as fld, fields_service
    sheet = (sheet or "").strip()
    if sheet not in _POOL_SPECS:
        raise ServiceError("不支持的参考池", code="VALIDATION_ERROR")
    values = dict(values or {})
    scoped_book = None
    if project.project_type == "silver_books":
        if book_id is None:
            book_id = values.pop("book_id", None)
        scoped_book = validate_creation_book_id(project, sheet, book_id)
    for key in _POOL_REQUIRED[sheet]:
        if not str(values.get(key, "") or "").strip():
            raise ServiceError(f"{_POOL_LABELS.get(key, key)} 不能为空",
                               code="VALIDATION_ERROR")
    fields_service.ensure_fields(user, project, getattr(fld, _POOL_SPECS[sheet]))
    if sheet == "io" and project.project_type != "silver_books":
        scoped_book = _valid_book_id(project.id, book_id)
    _check_pool_unique(project.id, sheet, _POOL_UNIQUE[sheet], values,
                       book_id=scoped_book)
    return create_item(user, project, values, sheet=sheet,
                       book_id=scoped_book, commit=commit)


def update_item(user: LMUser, project: Project, item: TestItemRow,
                version: int, changes: dict[str, Any],
                *, commit: bool = True) -> TestItemRow:
    from ...collab import writeback
    writeback.lock_project(project.id)
    # Callers load the row before acquiring this lock. Refresh only after the
    # lock so CAS reports the committed winner, including materializer writes.
    writeback.refresh_row(item)
    with db.session.no_autoflush:
        status, deleted_at = (db.session.query(Project.status, Project.deleted_at)
                              .filter(Project.id == project.id).one())
    if status not in ("draft", "active") or deleted_at is not None:
        raise ServiceError("项目当前不可编辑", code="PROJECT_LOCKED")
    if item.project_id != project.id or item.deleted_at is not None:
        raise ServiceError("测试项不存在", code="NOT_FOUND")
    if version != item.version:
        raise VersionConflict(version, item.version, item.to_dict())
    old = item.to_dict()
    specs = field_specs(project.id)
    spec_by_key = {s.field_key: s for s in specs}
    errors: list = []
    coerced: dict[str, Any] = {}
    for key, raw in changes.items():
        spec = spec_by_key.get(key)
        if spec is None or spec.is_readonly:
            continue
        value, errs = validation.validate_value(
            spec, raw, unique_checker=_unique_checker(
                project.id, key, item.id, book_id=item.book_id))
        coerced[key] = value
        errors.extend(errs)
    if validation.has_blocking(errors):
        raise ServiceError("输入数据校验失败", code="VALIDATION_ERROR",
                           details=[e.to_dict() for e in errors])
    # Keep the guarded claim even with the project lock: other legacy writers
    # may still update rows directly. Validation has not mutated the row yet.
    claimed = (db.session.query(TestItemRow)
               .filter(TestItemRow.id == item.id,
                       TestItemRow.project_id == project.id,
                       TestItemRow.deleted_at.is_(None),
                       TestItemRow.version == version)
               .update({TestItemRow.version: version + 1},
                       synchronize_session=False))
    if not claimed:
        writeback.refresh_row(item)
        raise VersionConflict(version, item.version, item.to_dict())
    # The guarded UPDATE already stored this version. Mark it committed in the
    # identity map so another commit=False update does not rebase it as a local
    # increment when refreshing the same row.
    set_committed_value(item, "version", version + 1)
    _apply_values(item, coerced, specs)
    item.updated_by = user.id
    item.updated_at = _utcnow()
    new = item.to_dict()
    # Diff the serialized fields, not request keys: aliases and coercion can
    # change additional keys, and ignored/read-only fields must not be mirrored.
    # Include accepted supplied fields even when unchanged: reasserting a value
    # can repair an older persisted Doc whose original delivery was lost.
    effective = {key: new[key] for key in coerced if key in new}
    effective.update({key: value for key, value in new.items()
                      if key not in _MATERIALIZE_SKIP and old.get(key) != value})
    effective["version"] = item.version
    writeback.enqueue_fields(project.id, item, effective)
    audit.record("item.update", actor_id=user.id, object_type="item",
                 object_id=item.id, project_id=project.id,
                 old_value=old, new_value=new)
    if commit:
        db.session.commit()
    return item


def _apply_values(item: TestItemRow, coerced: dict[str, Any], specs: list) -> None:
    for spec in specs:
        if spec.is_readonly:
            continue
        if spec.field_key in coerced:
            item.set_field(spec.field_key, coerced[spec.field_key])


def duplicate_item(user: LMUser, project: Project, item: TestItemRow) -> TestItemRow:
    data = item.to_dict()
    data.pop("id", None)
    data["case_id"] = _next_case_id(project.id, item.case_id, book_id=item.book_id)
    return create_item(user, project, data, sheet=item.sheet, book_id=item.book_id)


def _next_case_id(project_id: int, base: str,
                  book_id: Optional[int] = None) -> str:
    candidate = f"{base}_copy"
    n = 1
    while _case_id_exists(project_id, candidate, book_id):
        n += 1
        candidate = f"{base}_copy{n}"
    return candidate


def _next_case_ids(project_id: int, bases: list[str],
                   book_id: Optional[int] = None) -> list[str]:
    prefixes = {f"{base}_copy" for base in bases}
    taken = {
        case_id for case_id, in db.session.query(TestItemRow.case_id).filter(
            TestItemRow.project_id == project_id,
            TestItemRow.deleted_at.is_(None),
            (TestItemRow.book_id == book_id)
            if book_id is not None else TestItemRow.book_id.is_(None),
            db.or_(*(
                TestItemRow.case_id == prefix
                for prefix in sorted(prefixes)
            ), *(
                TestItemRow.case_id.like(f"{prefix}_%")
                for prefix in sorted(prefixes)
            )),
        )
    }
    out: list[str] = []
    for base in bases:
        candidate = f"{base}_copy"
        n = 1
        while candidate in taken:
            n += 1
            candidate = f"{base}_copy{n}"
        taken.add(candidate)
        out.append(candidate)
    return out


def soft_delete_item(user: LMUser, project: Project, item: TestItemRow,
                     *, commit: bool = True) -> None:
    old = item.to_dict()
    item.deleted_at = _utcnow()
    item.deleted_by = user.id
    audit.record("item.delete", actor_id=user.id, object_type="item",
                 object_id=item.id, project_id=project.id, old_value=old)
    if commit:
        db.session.commit()


def restore_item(user: LMUser, project: Project, item_id: int,
                 *, commit: bool = True) -> TestItemRow:
    item = TestItemRow.query.filter_by(id=item_id, project_id=project.id).first()
    if item is None or item.deleted_at is None:
        raise ServiceError("回收站中无此记录", code="NOT_FOUND")
    item.deleted_at = None
    # Cleared alongside the timestamp: a restored row that keeps its old
    # deleter would name the wrong person if it is ever deleted again by
    # someone else and the second delete happens to miss this field.
    item.deleted_by = None
    audit.record("item.restore", actor_id=user.id, object_type="item",
                 object_id=item.id, project_id=project.id)
    if commit:
        db.session.commit()
    return item


# --------------------------------------------------------------------------- #
# Multi-row operations (Excel-style: copy / delete / move several rows at once)
# --------------------------------------------------------------------------- #
def _live_rows_by_ids(project_id: int, ids: list[int]) -> list[TestItemRow]:
    if not ids:
        return []
    rows = TestItemRow.query.filter(
        TestItemRow.project_id == project_id,
        TestItemRow.id.in_(ids),
        TestItemRow.deleted_at.is_(None),
    ).order_by(TestItemRow.row_order.asc()).all()
    return rows


def bulk_soft_delete(user: LMUser, project: Project, ids: list[int],
                     *, commit: bool = True) -> int:
    """Soft-delete several rows at once; returns the number actually removed."""
    rows = _live_rows_by_ids(project.id, ids)
    now = _utcnow()
    for item in rows:
        old = item.to_dict()
        item.deleted_at = now
        item.deleted_by = user.id
        audit.record("item.delete", actor_id=user.id, object_type="item",
                     object_id=item.id, project_id=project.id, old_value=old)
    if commit:
        db.session.commit()
    return len(rows)


def bulk_duplicate(user: LMUser, project: Project,
                   ids: list[int], *, commit: bool = True) -> list[TestItemRow]:
    """Duplicate several rows, inserting the copies right below the selection
    block (in the original order). The copies share one validation pass and one
    row-order gap, instead of shifting the same suffix once per row."""
    if not project.is_editable:
        raise ServiceError("项目当前不可编辑", code="PROJECT_LOCKED")
    rows = _live_rows_by_ids(project.id, ids)
    sheets = {row.sheet for row in rows}
    if len(sheets) > 1:
        raise MixedSheetMove("只能复制同一工作表内的测试项")

    from . import fields as fld
    sheet = rows[0].sheet or fld.DEFAULT_SHEET
    specs = [s for s in field_specs(project.id) if getattr(s, "sheet", "test") == sheet]
    book_ids = _valid_creation_book_ids(
        project, sheet, {row.book_id for row in rows})
    defs = {f.field_key: f for f in list_fields(project.id, active_only=True)}
    case_ids = _next_case_ids(project.id, [row.case_id or "" for row in rows])

    prepared: list[tuple[TestItemRow, dict[str, Any]]] = []
    for src, case_id in zip(rows, case_ids):
        data = {key: value for key, value in src.to_dict().items()
                if key not in {"id", "uuid", "version", "updated_at", "updated_by"}
                and not key.startswith("review_")}
        data["case_id"] = case_id
        for key, fdef in defs.items():
            current = data.get(key)
            empty = current is None or (
                isinstance(current, str) and current.strip() == "")
            if empty and fdef.default_value not in (None, ""):
                data[key] = fdef.default_value
        coerced, errors = validation.validate_record(
            specs, data,
            unique_checker=_unique_checker(
                project.id, "case_id", None, book_id=src.book_id),
            enforce_required=False)
        if validation.has_blocking(errors):
            raise ServiceError("输入数据校验失败", code="VALIDATION_ERROR",
                               details=[e.to_dict() for e in errors])
        prepared.append((src, coerced))

    target_order = rows[-1].row_order + 1
    _shift_row_orders(project.id, target_order, len(rows))
    created: list[TestItemRow] = []
    for index, (src, coerced) in enumerate(prepared):
        item = _duplicate_row(project, user, src, target_order + index)
        _apply_values(item, coerced, specs)
        item.case_id = case_ids[index]
        db.session.add(item)
        created.append(item)
    db.session.flush()
    for item in created:
        audit.record("item.create", actor_id=user.id, object_type="item",
                     object_id=item.id, project_id=project.id,
                     new_value=item.to_dict())
    if commit:
        db.session.commit()
    return created


def _duplicate_row(project: Project, user: LMUser, source: TestItemRow,
                   row_order: int) -> TestItemRow:
    return TestItemRow(
        project_id=project.id,
        row_order=row_order,
        sheet=source.sheet,
        book_id=source.book_id,
        created_by=user.id,
        updated_by=user.id,
        version=1,
    )


class MixedSheetMove(ValueError):
    """Raised when a reorder selection spans more than one editor sheet."""


def _normalize_move_place(place: str) -> str:
    if not isinstance(place, str):
        raise ValueError("place must be 'before' or 'after'")
    if place in ("before", "above"):
        return "before"
    if place in ("after", "below"):
        return "after"
    raise ValueError("place must be 'before' or 'after'")


def plan_move(ordered: list[tuple], selected, direction: Optional[str] = "up",
              *, target_id: Optional[int] = None,
              place: str = "before") -> dict[int, int]:
    """Pure reorder planner. Returns ``{row_id: new_row_order}`` for the rows
    whose position actually changes; ``{}`` when the move is a no-op.

    ``ordered`` is the project's live rows as ``(id, sheet, row_order)`` tuples
    sorted by ``row_order``.

    Reordering is scoped to a SINGLE sheet. ``row_order`` is project-wide (see
    ``_max_row_order``, which does not filter by sheet), so rows belonging to
    different sheets are interleaved in one sequence. Swapping raw neighbours
    would therefore trade a row's slot with a row from another sheet, leaving
    the visible order of *both* sheets unchanged — a move that silently does
    nothing while still rewriting ``row_order`` and recording an audit entry.
    Instead the selected sheet's rows are permuted among the slots that sheet
    already occupies, so every other sheet keeps its positions untouched and the
    global sequence stays gap-free.

    Kept free of database access so the ordering rules can be tested directly.
    """
    if target_id is not None:
        norm_place = _normalize_move_place(place)
        if isinstance(target_id, bool):
            raise ValueError("target_id must be an integer")
        tid = int(target_id)
        sel = set(int(i) for i in (selected or []))
        if not sel:
            return {}
        sheets = set(sheet for (rid, sheet, _o) in ordered if rid in sel)
        if len(sheets) > 1:
            raise MixedSheetMove("selection spans sheets: %s" % sorted(sheets))
        target_sheets = [sheet for (rid, sheet, _o) in ordered if rid == tid]
        if not target_sheets:
            raise LookupError("target_id not found")
        if not sheets:
            return {}
        sheet = sheets.pop()
        if target_sheets[0] != sheet:
            raise MixedSheetMove(
                "target sheet %r differs from selection sheet %r"
                % (target_sheets[0], sheet))
        if tid in sel:
            return {}
        rows = [(rid, order) for (rid, s, order) in ordered if s == sheet]
        slots = [order for (_rid, order) in rows]
        before = dict(rows)
        moving = [rid for (rid, _o) in rows if rid in sel]
        remaining = [rid for (rid, _o) in rows if rid not in sel]
        anchor_idx = remaining.index(tid)
        insert_at = anchor_idx if norm_place == "before" else anchor_idx + 1
        new_ids = remaining[:insert_at] + moving + remaining[insert_at:]
        return {rid: slots[pos] for pos, rid in enumerate(new_ids)
                if before[rid] != slots[pos]}

    if direction not in ("up", "down"):
        raise ValueError("direction must be 'up' or 'down'")
    sel = set(int(i) for i in (selected or []))
    if not sel:
        return {}
    sheets = set(sheet for (rid, sheet, _o) in ordered if rid in sel)
    if len(sheets) > 1:
        raise MixedSheetMove("selection spans sheets: %s" % sorted(sheets))
    if not sheets:
        return {}
    sheet = sheets.pop()
    rows = [(rid, order) for (rid, s, order) in ordered if s == sheet]
    ids = [rid for (rid, _o) in rows]
    slots = [order for (_rid, order) in rows]
    before = dict(rows)

    idxs = [i for i, rid in enumerate(ids) if rid in sel]
    if direction == "up":
        for i in idxs:  # top-down so the block slides up as a unit
            if i - 1 >= 0 and ids[i - 1] not in sel:
                ids[i - 1], ids[i] = ids[i], ids[i - 1]
    else:
        for i in reversed(idxs):  # bottom-up for a downward slide
            if i + 1 < len(ids) and ids[i + 1] not in sel:
                ids[i + 1], ids[i] = ids[i], ids[i + 1]

    return {rid: slots[pos] for pos, rid in enumerate(ids)
            if before[rid] != slots[pos]}


def plan_move_to(ordered: list[tuple], selected, target_id: int,
                 place: str = "before") -> dict[int, int]:
    """Pure reorder planner for arbitrary-anchor block moves."""
    return plan_move(ordered, selected, None, target_id=target_id, place=place)


def move_items(user: LMUser, project: Project, ids: list[int],
               direction: Optional[str] = "up", *,
               target_id: Optional[int] = None,
               place: str = "before",
               commit: bool = True) -> int:
    """Move the selected rows one position up or down within their own sheet
    (block move), or before/after ``target_id``. Returns the number of rows
    the caller selected."""
    norm_place = "before"
    if target_id is None:
        if direction not in ("up", "down"):
            raise ServiceError("方向无效", code="VALIDATION_ERROR")
    else:
        if isinstance(target_id, bool):
            raise ServiceError("目标行无效", code="VALIDATION_ERROR")
        try:
            target_id = int(target_id)
        except (TypeError, ValueError):
            raise ServiceError("目标行无效", code="VALIDATION_ERROR")
        try:
            norm_place = _normalize_move_place(place)
        except ValueError:
            raise ServiceError("位置无效", code="VALIDATION_ERROR")
    sel = set(int(i) for i in (ids or []))
    if not sel:
        return 0
    from ...collab import writeback
    writeback.lock_project(project.id)
    rows = TestItemRow.query.filter(
        TestItemRow.project_id == project.id,
        TestItemRow.deleted_at.is_(None),
    ).order_by(TestItemRow.row_order.asc()).all()
    try:
        changes = plan_move(
            [(r.id, r.sheet, r.row_order) for r in rows], sel, direction,
            target_id=target_id, place=norm_place)
    except MixedSheetMove:
        raise ServiceError("不能跨 Sheet 移动行", code="VALIDATION_ERROR")
    except LookupError:
        raise ServiceError("目标行不存在", code="NOT_FOUND")
    if changes:
        for r in rows:
            if r.id in changes:
                r.row_order = changes[r.id]
        reorder_value = (
            {"moved": sorted(sel), "direction": direction}
            if target_id is None
            else {"moved": sorted(sel), "target_id": int(target_id), "place": norm_place}
        )
        audit.record("item.reorder", actor_id=user.id, object_type="project",
                     object_id=project.id, project_id=project.id,
                     new_value=reorder_value)
        if commit:
            db.session.commit()
    return len(sel)


# --------------------------------------------------------------------------- #
# Materialization (CRDT / Y.Doc -> DB reconcile)
#
# In collaboration mode the per-project Y.Doc is the source of truth for row
# content and ordering; the database is a materialized projection written back
# by a single writer (the collab server). These helpers upsert rows keyed by
# ``TestItemRow.uuid`` WITHOUT optimistic-lock conflicts (the Y.Doc already
# resolved the merge) and let the caller batch a whole snapshot into one
# transaction. They must only be invoked from the single materialization path
# — see design doc §1.6 "单一写者边界".
# --------------------------------------------------------------------------- #

# Row-state keys that materialization manages itself and must never copy blindly
# from the Y.Map onto the row (identity / ordering / audit bookkeeping).
_MATERIALIZE_SKIP = frozenset({
    "id", "uuid", "row_order", "sheet", "book_id", "version",
    "created_at", "created_by", "updated_at", "updated_by",
})


def _apply_materialized_values(item: TestItemRow, state: dict[str, Any]) -> None:
    """Copy field values from a Y.Map snapshot onto the row.

    Bypasses spec validation on purpose: the Y.Doc is authoritative, so we
    persist exactly what collaborators agreed on. Identity/ordering keys in
    ``_MATERIALIZE_SKIP`` are handled by the caller.
    """
    for key, value in state.items():
        if key in _MATERIALIZE_SKIP:
            continue
        item.set_field(key, value)


def _row_needs_materialize(item: Optional[TestItemRow], state: dict[str, Any],
                           *, row_order: int) -> bool:
    """Return False when *item* is live at *row_order* and already matches *state*.

    Mirrors :func:`_apply_materialized_values` and :meth:`TestItemRow.set_field`
    without touching the ORM session or opening a ``SAVEPOINT``, eliminating
    thousands of no-op ``SAVEPOINT`` / ``RELEASE SAVEPOINT`` round-trips during
    periodic whole-sheet CRDT flushes.
    """
    if item is None or item.deleted_at is not None or item.row_order != row_order:
        return True
    cv = item.custom_values or {}
    for key, value in state.items():
        if key in _MATERIALIZE_SKIP:
            continue
        col = item._SYSTEM_COLUMN.get(key)
        if col is not None:
            expected = "" if (value is None and col in item._NOT_NULL_STR_COLUMNS) else value
            if getattr(item, col) != expected:
                return True
        elif key not in cv or cv[key] != value:
            return True
    return False


def materialize_create(user: LMUser, project: Project, state: dict[str, Any],
                       *, sheet: Optional[str] = None,
                       row_order: Optional[int] = None,
                       commit: bool = False) -> TestItemRow:
    """Insert a new row for a Y.Map that has no DB row yet.

    Preserves the Y.Map ``uuid`` so subsequent reconciles find the same row.
    Keeps ``case_id`` auto-generation so identity/NOT NULL invariants hold even
    though field validation is skipped.
    """
    from . import fields as fld
    row_sheet = sheet or state.get("sheet") or fld.DEFAULT_SHEET
    if row_sheet not in fld.SHEETS:
        row_sheet = fld.DEFAULT_SHEET
    order = row_order if row_order is not None else _max_row_order(project.id) + 1
    row_book_id = validate_creation_book_id(project, row_sheet, state.get("book_id"))
    kwargs: dict[str, Any] = dict(
        project_id=project.id, sheet=row_sheet, book_id=row_book_id,
        row_order=order,
        created_by=user.id, updated_by=user.id, version=1)
    row_uuid = (state.get("uuid") or "").strip()
    if row_uuid:
        kwargs["uuid"] = row_uuid
    item = TestItemRow(**kwargs)
    _apply_materialized_values(item, state)
    if not (item.case_id or "").strip():
        item.case_id = _auto_case_id(project.id, book_id=row_book_id)
    db.session.add(item)
    db.session.flush()
    audit.record("item.materialize", actor_id=user.id, object_type="item",
                 object_id=item.id, project_id=project.id, new_value=item.to_dict())
    if commit:
        db.session.commit()
    return item


def _materialize_apply(user: LMUser, project: Project, item: TestItemRow,
                       changes: dict[str, Any]) -> bool:
    """Apply Y.Map values to ``item``; return True only if something changed.

    A debounced collab flush replays the WHOLE sheet, so on a typical flush all
    but one row arrive byte-identical to what is already stored. Writing them
    anyway is not merely wasteful — it corrupts the audit trail: one edited cell
    in a 200-row sheet used to bump ``version`` on all 200 rows and emit 200
    ``item.materialize`` entries, 199 of which render as an audit entry with an
    EMPTY field-level diff (``diff_values`` filters version/updated_at out).

    So the no-op rows are skipped entirely: no version bump, no ``updated_at``
    churn, no audit record. ``db.session.is_modified`` compares column values
    (JSON columns included, verified), so a genuine edit, a changed custom
    field, or a pure reorder all still register.
    """
    old = item.to_dict()
    # Clearing deleted_at BEFORE the dirty check is what makes a resurrect count
    # as a change even when every other field matches. Keep it in this order.
    if item.deleted_at is not None:
        item.deleted_at = None
        item.deleted_by = None
    _apply_materialized_values(item, changes)
    if not db.session.is_modified(item, include_collections=False):
        return False
    item.version += 1
    item.updated_by = user.id
    item.updated_at = _utcnow()
    audit.record("item.materialize", actor_id=user.id, object_type="item",
                 object_id=item.id, project_id=project.id,
                 old_value=old, new_value=item.to_dict())
    return True


def materialize_update(user: LMUser, project: Project, item: TestItemRow,
                       changes: dict[str, Any], *,
                       commit: bool = False) -> TestItemRow:
    """Apply Y.Map field values to an existing row without a version check.

    Unlike :func:`update_item` this never raises :class:`VersionConflict` — the
    CRDT already merged concurrent edits — and it resurrects a row that had been
    soft-deleted but has reappeared in the Y.Array. ``version`` is bumped so
    downstream consumers (SSE/export) can detect the change, but only when the
    row actually changed (see :func:`_materialize_apply`).
    """
    _materialize_apply(user, project, item, changes)
    if commit:
        db.session.commit()
    return item


def materialize_sheet(user: LMUser, project: Project, sheet: str,
                      rows: list[dict[str, Any]], *,
                      commit: bool = True,
                      actor_by_uuid: Optional[dict[str, LMUser]] = None) -> dict[str, int]:
    """Reconcile one sheet against a Y.Array snapshot (list of row-state dicts).

    Ordering rules (single writer, whole reconcile is one transaction):

    * uuid present in DB   -> update fields, ``row_order`` = 1-based index
                              (a row that is byte-identical to the stored one is
                              left completely untouched and counted under
                              ``unchanged``; see :func:`_materialize_apply`)
    * uuid absent in DB    -> create at that index
    * a soft-deleted uuid that reappears -> resurrected via ``materialize_update``
    * a live DB row whose uuid is absent from the snapshot -> soft delete

    ``rows`` is exactly what ``Y.Array.to_py()`` yields for the sheet, in visual
    order. Every element must carry its ``uuid`` (malformed rows are skipped).
    Returns a ``{created, updated, removed, failed, total, errors}`` summary
    where ``errors`` maps ``uuid -> {"cells": [field_key, ...], "message": str}``
    for rows that could not be persisted.

    Per-row isolation (design §12.2): a single bad row must never block the rest
    of the sheet. Each row is validated (non-blocking / draft mode, so a
    half-typed live edit is not flagged) and then written inside its own
    SAVEPOINT. A blocking validation error keeps the last good DB value for that
    row; a database-level failure rolls back only that row's savepoint. Either
    way the offending ``uuid`` is reported back through ``errors`` and the loop
    continues, so healthy rows still materialize.

    ``actor_by_uuid`` optionally attributes individual rows to the collaborator
    who was editing them (derived from Awareness, design §7.1 step 4): a row's
    create/update is credited to ``actor_by_uuid[uuid]`` when present, otherwise
    to the batch ``user``. Soft-deletions always use the batch ``user`` (nobody's
    cursor sits on a row that has just disappeared).
    """
    from . import fields as fld
    from ...collab import writeback
    from ...models import RowWriteback
    writeback.lock_project(project.id)
    row_sheet = sheet if sheet in fld.SHEETS else fld.DEFAULT_SHEET
    # Read the entire pending set under the same lock as API writes. A bounded
    # delivery batch is insufficient here: every unmirrored field is protected.
    pending: dict[str, dict[str, Any]] = {}
    for entry in (RowWriteback.query.filter_by(
            project_id=project.id, sheet=row_sheet, applied_at=None)
            .order_by(RowWriteback.id.asc()).all()):
        pending.setdefault(entry.row_uuid, {}).update(
            writeback.expand_aliases(entry.payload or {}))
    by_uuid = actor_by_uuid or {}
    # Validate only fields that belong to this sheet, so a required cell on
    # another tab never flags a const/lib row and vice-versa.
    specs = [s for s in field_specs(project.id)
             if getattr(s, "sheet", fld.DEFAULT_SHEET) == row_sheet]
    existing: dict[str, TestItemRow] = {
        r.uuid: r for r in TestItemRow.query.filter_by(
            project_id=project.id, sheet=row_sheet).populate_existing().all()}
    seen: set[str] = set()
    created = updated = failed = unchanged = 0
    errors: dict[str, dict[str, Any]] = {}
    for index, state in enumerate(rows, start=1):
        row_uuid = (state.get("uuid") or "").strip()
        if not row_uuid:
            continue
        seen.add(row_uuid)
        if row_uuid in pending:
            state = {**state, **pending[row_uuid]}
        item = existing.get(row_uuid)
        if not _row_needs_materialize(item, state, row_order=index):
            unchanged += 1
            continue
        # Non-blocking validation: live collaboration means rows are constantly
        # mid-edit, so required-but-blank is tolerated (enforce_required=False);
        # only hard errors (bad number/date/enum) mark the cell.
        _, verrs = validation.validate_record(
            specs, state, enforce_required=False)
        blocking = [e for e in verrs if e.severity == "blocking"]
        if blocking:
            errors[row_uuid] = {
                "cells": [e.field for e in blocking],
                "message": "；".join(e.message for e in blocking)}
            failed += 1
            continue
        row_actor = by_uuid.get(row_uuid) or user
        try:
            with db.session.begin_nested():
                if item is None:
                    materialize_create(row_actor, project, state,
                                       sheet=row_sheet, row_order=index,
                                       commit=False)
                    is_create, changed = True, True
                else:
                    item.row_order = index
                    changed = _materialize_apply(row_actor, project, item, state)
                    is_create = False
        except Exception as exc:  # noqa: BLE001 - one row must not poison others
            errors[row_uuid] = {
                "cells": [],
                "message": f"物化失败：{exc.__class__.__name__}"}
            failed += 1
            _log.warning("materialize row %s (sheet=%s) failed: %s",
                         row_uuid, row_sheet, exc)
            continue
        if is_create:
            created += 1
        elif changed:
            updated += 1
        else:
            unchanged += 1
    now = _utcnow()
    removed = 0
    for row_uuid, item in existing.items():
        if row_uuid not in seen and item.deleted_at is None:
            old = item.to_dict()
            item.deleted_at = now
            audit.record("item.materialize_delete", actor_id=user.id,
                         object_type="item", object_id=item.id,
                         project_id=project.id, old_value=old)
            removed += 1
    if commit:
        db.session.commit()
    return {"created": created, "updated": updated, "removed": removed,
            "failed": failed, "unchanged": unchanged, "total": len(rows),
            "errors": errors}


def sheet_uuid_index(project_id: int, sheet: str) -> dict[str, tuple[int, int]]:
    """Map ``uuid -> (id, version)`` for the live rows of a sheet.

    Used by the collab materializer to write the authoritative primary key and
    version back into the Y.Doc after a reconcile, so client-created rows (which
    start with a temporary negative ``id``) pick up their real DB id.
    """
    from . import fields as fld
    row_sheet = sheet if sheet in fld.SHEETS else fld.DEFAULT_SHEET
    rows = TestItemRow.query.filter_by(
        project_id=project_id, sheet=row_sheet, deleted_at=None).all()
    return {r.uuid: (r.id, int(r.version or 0)) for r in rows}
