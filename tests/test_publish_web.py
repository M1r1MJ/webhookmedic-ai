"""Pruebas locales de scripts/publish_web.py (sin llamar a AWS)."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import publish_web as pw  # noqa: E402


@pytest.fixture
def files(tmp_path, monkeypatch):
    (tmp_path / "assets/css").mkdir(parents=True)
    (tmp_path / "assets/js").mkdir(parents=True)
    (tmp_path / "assets/fonts").mkdir(parents=True)
    (tmp_path / "index.html").write_text(
        '<link rel="stylesheet" href="assets/css/app.css">\n'
        '<script src="config.js" defer></script>\n<script src="assets/js/app.js" defer></script>', encoding="utf-8")
    (tmp_path / "config.js").write_text("window.WEBHOOKMEDIC_CONFIG = {};", encoding="utf-8")
    (tmp_path / "config.example.js").write_text("// plantilla", encoding="utf-8")
    (tmp_path / ".secreto").write_text("x", encoding="utf-8")
    (tmp_path / "assets/css/app.css").write_text("body{}", encoding="utf-8")
    (tmp_path / "assets/js/app.js").write_text("1", encoding="utf-8")
    (tmp_path / "assets/fonts/f.woff2").write_bytes(b"\0")
    (tmp_path / "assets/fonts/LICENSE.txt").write_text("OFL", encoding="utf-8")
    monkeypatch.setattr(pw, "WEB", tmp_path)
    return pw.collect()


def test_no_sube_plantilla_ni_ocultos(files):
    assert "config.example.js" not in files and ".secreto" not in files
    assert {"index.html", "config.js", "assets/css/app.css", "assets/js/app.js"} <= set(files)


def test_cache_control():
    assert pw.cache_control("index.html") == pw.cache_control("config.js") == pw.NO_CACHE
    for k in ("assets/js/app.js", "assets/css/app.css", "assets/fonts/f.woff2"):
        assert pw.cache_control(k) == pw.LONG
    assert pw.cache_control("assets/fonts/LICENSE.txt") == pw.DAY


def test_versiona_css_y_js_pero_no_config(files):
    html = pw.version_assets(files)["index.html"].decode()
    assert re.search(r'href="assets/css/app\.css\?v=[0-9a-f]{10}"', html)
    assert re.search(r'src="assets/js/app\.js\?v=[0-9a-f]{10}"', html)
    assert 'src="config.js"' in html  # sin versión: siempre no-cache


def test_hash_cambia_con_el_contenido(files):
    a = pw.version_assets(files)["index.html"]
    files["assets/js/app.js"] = b"2"
    assert pw.version_assets(files)["index.html"] != a


def test_index_real_referencia_archivos_existentes():
    real = pw.version_assets(pw.collect()) if (pw.WEB / "config.js").exists() else None
    if real is None:
        pytest.skip("web/config.js no existe en esta máquina")
    assert b"?v=" in real["index.html"]
