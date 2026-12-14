"""Deterministic numbering for the optional Japanese field-handoff layout."""

import re

from .evidence import need, text

GROUP_FIELDS = ("category", "category_name", "viewpoint", "test_no")
TOKEN = re.compile(r"\{(category|test_no)(?::0([1-6])d)?\}|[A-Za-z0-9_.-]+")


def _id_renderer(template):
    need(isinstance(template, str) and 1 <= len(template) <= 64, "invalid test ID format")
    tokens = list(TOKEN.finditer(template))
    need("".join(t[0] for t in tokens) == template
         and sorted(t[1] for t in tokens if t[1]) == ["category", "test_no"],
         "test ID format must contain category and test_no once each (literal letters/digits/_.- only)")

    def render(category, test_no):
        values = {"category": category, "test_no": test_no}
        result = "".join(str(values[t[1]]).zfill(int(t[2] or "0")) if t[1] else t[0] for t in tokens)
        need(result[0].isalnum(), "test ID must start with a letter or digit")
        return result

    return render


def _positive(value):
    return type(value) is int and 1 <= value <= 999999


def group_rows(layout, rows, *, case_ids=None):
    need(isinstance(layout, dict)
         and {"categories", "classifications"} <= set(layout)
         <= {"id_format", "categories", "classifications", "first_test_no", "test_numbers"},
         "invalid Japanese work_layout")
    need(("id_format" in layout) == (case_ids is None), "choose either existing case_ids or a new id_format")
    render = _id_renderer(layout["id_format"]) if case_ids is None else None
    categories = layout["categories"]
    need(isinstance(categories, dict) and categories, "provide approved category code/name pairs")
    for key, name in categories.items():
        need(isinstance(key, str) and re.fullmatch(r"[1-9][0-9]{0,5}", key),
             "category codes must be positive decimal keys without padding")
        need(isinstance(name, str) and 0 < len(name) <= 160 and name == name.strip()
             and not any(ord(c) < 32 for c in name), f"invalid category name: {key}")
    classifications = layout["classifications"]
    need(isinstance(classifications, dict) and set(classifications) == set(rows),
         "provide exactly one classification for each objective")
    start = layout.get("first_test_no", 1)
    need(_positive(start), "invalid first_test_no")
    pinned = layout.get("test_numbers")
    if "test_numbers" in layout:
        need("first_test_no" not in layout and isinstance(pinned, dict) and set(pinned) == set(rows),
             "test_numbers must pin every objective and cannot be combined with first_test_no")
    next_no, cases, seen_ids, positions = {}, {}, set(), set()
    for oid in rows:
        classification = classifications[oid]
        need(isinstance(classification, dict) and set(classification) == {"category", "viewpoint"},
             f"invalid classification shape: {oid}")
        category = classification["category"]
        need(_positive(category) and str(category) in categories, f"unclassified or unknown category: {oid}")
        viewpoint = text(classification["viewpoint"], f"test viewpoint: {oid}")
        need(viewpoint == viewpoint.strip() and len(viewpoint) <= 160 and not any(ord(c) < 32 for c in viewpoint),
             f"invalid test viewpoint: {oid}")
        number = pinned[oid] if pinned is not None else next_no.get(category, start)
        need(_positive(number) and (category, number) not in positions, f"invalid or duplicate test number: {oid}")
        positions.add((category, number))
        next_no[category] = number + 1
        case_id = render(category, number) if render else case_ids[oid]
        need(case_id not in seen_ids, f"test ID format produced duplicate ID: {case_id}")
        seen_ids.add(case_id)
        cases[oid] = {"category": category, "category_name": categories[str(category)], "viewpoint": viewpoint,
                      "test_no": number, "validation_id": case_id}
    return dict(sorted(cases.items(), key=lambda item: (item[1]["category"], item[1]["test_no"])))
