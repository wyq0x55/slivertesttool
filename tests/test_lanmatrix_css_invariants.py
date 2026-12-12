"""Static CSS invariants for the LAN Matrix styling contract.

The templates load plain CSS files, so a misspelled custom property fails
silently at runtime. These checks catch that class of regression without
starting Flask, PostgreSQL, or a browser.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS_DIR = ROOT / "app" / "static" / "css"
JS_DIR = ROOT / "app" / "static" / "js" / "lanmatrix"
TEMPLATE_DIR = ROOT / "app" / "templates" / "lanmatrix"

# Properties written at runtime rather than declared in a stylesheet.
RUNTIME_CSS_VARS = {
    "--avatar-hue": "identity hue set by projects.js, members.js and admin_console.js",
    "--p": "license ring progress set by admin_console.js",
    "--lm-collab-color": "per-peer collaboration colour set by grid.js",
}


def _css_texts():
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(CSS_DIR.glob("*.css"))}


def _strip_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def test_custom_properties_are_defined():
    texts = {name: _strip_comments(text) for name, text in _css_texts().items()}
    defined = set()
    for text in texts.values():
        defined.update(re.findall(r"(--[A-Za-z0-9_-]+)\s*:", text))

    missing = []
    for name, text in texts.items():
        for line_no, line in enumerate(text.splitlines(), 1):
            for variable in re.findall(r"var\((--[A-Za-z0-9_-]+)", line):
                if variable not in defined and variable not in RUNTIME_CSS_VARS:
                    missing.append(f"{name}:{line_no}: {variable}")

    assert not missing, "undefined CSS custom properties:\n" + "\n".join(missing)


def test_templates_have_no_inline_style_blocks():
    offenders = []
    for path in sorted(TEMPLATE_DIR.glob("*.html")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"<style\b", line, flags=re.I):
                offenders.append(f"{path.name}:{line_no}")
    assert not offenders, "inline <style> blocks belong in design-system.css:\n" + "\n".join(offenders)


def test_app_css_shim_is_retired():
    assert not (CSS_DIR / "app.css").exists(), "app.css was merged into design-system.css"
    base = (TEMPLATE_DIR / "base_lm.html").read_text(encoding="utf-8")
    assert "css/app.css" not in base
    assert base.index("css/lanmatrix.css") < base.index("css/design-system.css")


def test_lm_table_dialect_is_retired():
    offenders = []
    for name, text in _css_texts().items():
        if re.search(r"\.lm-table\b", _strip_comments(text)):
            offenders.append(f"css/{name}")
    for path in sorted(TEMPLATE_DIR.glob("*.html")):
        if re.search(r"\blm-table\b", path.read_text(encoding="utf-8")):
            offenders.append(f"templates/{path.name}")
    for path in sorted(JS_DIR.glob("*.js")):
        if re.search(r"\blm-table\b", path.read_text(encoding="utf-8")):
            offenders.append(f"js/{path.name}")
    assert not offenders, "retired .lm-table class still referenced in:\n" + "\n".join(offenders)


def test_legacy_token_aliases_are_retired():
    retired_tokens = {"--card", "--ink", "--muted", "--line", "--primary", "--primary-dark"}
    offenders = []
    for name, text in _css_texts().items():
        stripped = _strip_comments(text)
        for token in sorted(set(re.findall(r"--ds-[A-Za-z0-9_-]+", stripped))):
            offenders.append(f"css/{name}: {token}")
        for token in sorted(retired_tokens):
            if re.search(rf"{re.escape(token)}\b", stripped):
                offenders.append(f"css/{name}: {token}")
    assert not offenders, "retired legacy token aliases still referenced:\n" + "\n".join(offenders)


def test_legacy_bridge_selectors_are_retired():
    retired_classes = (
        "lm-has-side",
        "lm-page",
        "lm-page-head",
        "lm-login-card",
        "lm-statusbar",
        "lm-toolbar-rowops",
        "lm-progress",
        "lm-progress-bar",
        "verdict-pass",
        "verdict-fail",
        "verdict-error",
        "verdict-cancelled",
        "verdict-unknown",
    )
    pattern = re.compile(r"\.(?:" + "|".join(re.escape(cls) for cls in retired_classes) + r")\b")
    offenders = []
    for name, text in _css_texts().items():
        stripped = _strip_comments(text)
        for match in sorted(set(pattern.findall(stripped))):
            offenders.append(f"css/{name}: {match}")
    base = (TEMPLATE_DIR / "base_lm.html").read_text(encoding="utf-8")
    for cls in ("lm-body", "lm-has-side"):
        if re.search(rf"\b{cls}\b", base):
            offenders.append(f"templates/base_lm.html: {cls}")
    assert not offenders, "retired bridge selectors still present:\n" + "\n".join(offenders)


def test_templates_have_no_static_inline_style_attributes():
    offenders = []
    for path in sorted(TEMPLATE_DIR.glob("*.html")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in re.finditer(r'\bstyle\s*=\s*"([^"]*)"', line):
                value = match.group(1).strip()
                props = [part.split(":", 1)[0].strip() for part in value.split(";") if part.strip()]
                if props and all(prop in RUNTIME_CSS_VARS for prop in props):
                    continue
                offenders.append(f"{path.name}:{line_no}: style=\"{value}\"")
    assert not offenders, (
        "static inline style attributes belong in design-system.css:\n" + "\n".join(offenders)
    )


def test_component_css_uses_font_and_radius_tokens():
    font_size_px = re.compile(r"(?<![-\w])font-size\s*:\s*\d+(?:\.\d+)?px\b")
    font_shorthand_px = re.compile(r"(?<![-\w])font\s*:\s*[^;{}]*(?<![/\w-])\d+(?:\.\d+)?px\b")
    radius_px = re.compile(r"(?<![-\w])border-radius\s*:\s*[^;{}]*\b\d+(?:\.\d+)?px\b")

    offenders = []
    for name, text in _css_texts().items():
        stripped = _strip_comments(text)
        for line_no, line in enumerate(stripped.splitlines(), 1):
            for pattern in (font_size_px, font_shorthand_px, radius_px):
                for match in pattern.finditer(line):
                    offenders.append(f"css/{name}:{line_no}: {match.group(0).strip()}")

    assert not offenders, (
        "use --font-* and --radius-* tokens instead of literal px sizes/radii:\n"
        + "\n".join(offenders)
    )


def test_component_css_uses_color_and_mono_tokens():
    literal_hex_prop = re.compile(
        r"(?<![-\w])(?:color|background(?:-color)?|border-color|outline-color|fill|stroke)\s*:\s*#[0-9a-fA-F]{3,8}\b"
    )
    offenders = []
    for name, text in _css_texts().items():
        stripped = _strip_comments(text)
        for line_no, line in enumerate(stripped.splitlines(), 1):
            for match in literal_hex_prop.finditer(line):
                offenders.append(f"css/{name}:{line_no}: {match.group(0).strip()}")
            if "ui-monospace" in line and not re.search(r"--mono\s*:", line):
                offenders.append(f"css/{name}:{line_no}: raw ui-monospace stack (use var(--mono))")

    assert not offenders, (
        "use design tokens instead of literal hex colours or raw monospace stacks:\n"
        + "\n".join(offenders)
    )
