"""Cross-project UI contracts at the actual rendered route, independent of a browser."""
from __future__ import annotations

from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from flask import Flask, url_for

from app.routes import lanmatrix_pages as pages
from app.services.lanmatrix.projects_service import PROJECT_TYPES


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def find(self, name, **attrs):
        return [el for tag, el in self.tags if tag == name
                and all(el.get(key) == val for key, val in attrs.items())]


@pytest.fixture
def shell(monkeypatch):
    # The route asks for a user, a project and a role; fixture only those reads.
    # API authorization is unchanged and is exercised by its own suite.
    detail = {"id": 7, "name": "Synthetic", "code": "P7", "project_type": "silver"}
    who = {"id": 1, "username": "fixture", "display_name": "Fixture",
           "is_system_admin": False, "is_bootstrap_admin": False}
    user = SimpleNamespace(**who, must_change_password=False, to_dict=lambda: who)
    state = {"role": "reader"}
    monkeypatch.setattr(pages, "_current_user", lambda: user)
    monkeypatch.setattr(pages, "_project", lambda _id: SimpleNamespace(**detail, to_dict=lambda: detail))
    monkeypatch.setattr(pages.service, "role_in_project", lambda *_: state["role"])
    app = Flask("app")
    app.jinja_env.globals["static_asset_url"] = lambda name: url_for("static", filename=name)
    app.register_blueprint(pages.pages_bp)
    with app.test_client() as client:
        yield client, detail, state


@pytest.mark.parametrize("kind", PROJECT_TYPES)
@pytest.mark.parametrize("role", ["project_admin", "editor", "reviewer", "reader"])
def test_settings_only_offer_supported_and_authorized_destinations(shell, kind, role):
    client, project, state = shell
    project["project_type"], state["role"] = kind, role
    base = "/lanmatrix/projects/7"
    tags = Tags(client.get(base + "/members").get_data(as_text=True))
    # Exact tab class ensures we are checking the navigation visible to users,
    # not the central nav highlight registry or scripts containing the URL.
    tabs = {a["href"] for tag, a in tags.tags
            if tag == "a" and "tab" in a.get("class", "").split()}
    assert (base + "/members") in tabs
    assert ((base + "/audit") in tabs) == (role == "project_admin")
    assert ((base + "/trash") in tabs) == (kind != "unit_test" and role in {"project_admin", "editor"})
    assert ((base + "/settings/books") in tabs) == (kind == "silver_books")
    assert ((base + "/settings/binding") in tabs) == (kind == "unit_test")
    if kind != "unit_test":
        fields = Tags(client.get(base + "/fields").get_data(as_text=True))
        assert bool(fields.find("button", id="lm-add-field")) == (role == "project_admin")
        assert bool(fields.find("dialog", id="lm-field-dialog")) == (role == "project_admin")


@pytest.mark.parametrize("kind", PROJECT_TYPES)
def test_task_route_renders_one_selection_bar_and_keeps_engine_specific_statuses(shell, kind):
    client, project, _ = shell
    project["project_type"] = kind
    html = client.get("/lanmatrix/projects/7/tasks").get_data(as_text=True)
    tags = Tags(html)
    assert sum("lm-task-batch" in a.get("class", "").split() for _, a in tags.tags) == 1
    assert tags.find("input", id="ut-select-all" if kind == "unit_test" else "lm-check-all")
    assert ("机器判定" if kind == "unit_test" else "状态 / 结果") in html


def test_workspace_book_labels_are_scoped_to_each_run(app_ctx):
    from app.extensions import db
    from app.models import LMUser, Task, TestBook
    from app.services.lanmatrix.projects_service import create_project

    with app_ctx.app_context():
        user = LMUser.query.filter_by(is_system_admin=True).first()
        a = create_project(user, code="UI-A", name="A", project_type="silver_books")
        b = create_project(user, code="UI-B", name="B", project_type="silver_books")
        book = TestBook(project_id=a.id, name="Book A")
        db.session.add(book)
        db.session.flush()
        # Even a corrupted foreign reference cannot reveal a book from another project.
        db.session.add_all([Task(project_id=pid, task_key=key, book_id=book.id, test_id="same")
                            for pid, key in [(a.id, "T1"), (b.id, "T2")]])
        db.session.commit()
        aid, uid = a.id, user.id
    client = app_ctx.test_client()
    with client.session_transaction() as session:
        session["lm_user_id"] = uid
    rows = client.get("/api/v1/me/tasks").get_json()["data"]["tasks"]
    assert {r["task_id"]: r["book_name"] for r in rows} == {"T1": "Book A", "T2": ""}
    project = client.get(f"/api/v1/projects/{aid}/tasks").get_json()["data"]["tasks"]
    assert project[0]["book_name"] == "Book A"
