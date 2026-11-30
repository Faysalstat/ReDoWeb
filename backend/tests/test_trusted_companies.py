"""Admin CRUD + public listing for the "Trusted by leading companies" strip
(routers/admin/trusted_companies.py, routers/site_content.py,
services/trusted_company_service.py). Uses SQLite and a temp storage_root;
checks that logos are re-encoded, SVG/non-images are rejected, server-built
filenames block traversal, and replaced/deleted logo files are removed."""

import types
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.config import get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import TrustedCompany, User
from app.services import trusted_company_service

ADMIN_URL = "/api/v1/admin/trusted-companies"
PUBLIC_URL = "/api/v1/trusted-companies"


def _png(size=(40, 20), color=(200, 30, 30, 255)) -> bytes:
    out = BytesIO()
    Image.new("RGBA", size, color).save(out, "PNG")
    return out.getvalue()


SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, TrustedCompany.__table__])
    make = sessionmaker(bind=engine)
    with make() as db:
        admin = User(email="trusted-admin@example.com", is_email_verified=True, is_admin=True)
        db.add(admin)
        db.commit()
        admin_id = admin.id

    def _get_db():
        session = make()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(
        id=admin_id, is_admin=True, is_active=True
    )
    try:
        yield TestClient(app), tmp_path
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def _logo_files(root: Path) -> list[str]:
    folder = root / trusted_company_service.LOGOS_DIR
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _create(http, name="Acme", sort_order=0, data=None):
    return http.post(
        ADMIN_URL,
        data={"name": name, "sort_order": str(sort_order)},
        files={"logo": ("logo.png", data if data is not None else _png(), "image/png")},
    )


def test_create_lists_publicly_and_serves_logo(client):
    http, root = client
    res = _create(http, name="  Acme   Corp ")
    assert res.status_code == 201, res.text
    row = res.json()
    assert row["name"] == "Acme Corp"

    files = _logo_files(root)
    assert len(files) == 1 and files[0].endswith(".png")
    assert row["logo_url"] == f"/api/v1/trusted-companies/logos/{files[0]}"

    public = http.get(PUBLIC_URL).json()["items"]
    assert [(c["name"], c["logo_url"]) for c in public] == [("Acme Corp", row["logo_url"])]

    logo = http.get(row["logo_url"])
    assert logo.status_code == 200
    assert logo.headers["content-type"] == "image/png"
    assert logo.headers["x-content-type-options"] == "nosniff"
    Image.open(BytesIO(logo.content)).verify()


def test_public_list_is_ordered_by_sort_order(client):
    http, _ = client
    _create(http, name="Second", sort_order=20)
    _create(http, name="First", sort_order=10)
    assert [c["name"] for c in http.get(PUBLIC_URL).json()["items"]] == ["First", "Second"]


@pytest.mark.parametrize("data", [SVG, b"not an image", b""])
def test_create_rejects_non_raster_logos_and_writes_nothing(client, data):
    http, root = client
    res = _create(http, data=data)
    assert res.status_code == 422
    assert _logo_files(root) == []
    assert http.get(PUBLIC_URL).json()["items"] == []


def test_create_rejects_blank_name_before_writing_a_file(client):
    http, root = client
    assert _create(http, name="   ").status_code == 422
    assert _logo_files(root) == []


def test_create_requires_a_logo(client):
    http, _ = client
    assert http.post(ADMIN_URL, data={"name": "Acme"}).status_code == 422


def test_logo_is_downscaled(client):
    http, root = client
    _create(http, data=_png(size=(3000, 1000)))
    (name,) = _logo_files(root)
    with Image.open(root / trusted_company_service.LOGOS_DIR / name) as img:
        assert max(img.size) == get_settings().trusted_logo_max_side_px


def test_update_name_only_keeps_logo(client):
    http, root = client
    row = _create(http).json()
    res = http.put(f"{ADMIN_URL}/{row['id']}", data={"name": "Renamed", "sort_order": "5"})
    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Renamed"
    assert res.json()["sort_order"] == 5
    assert res.json()["logo_url"] == row["logo_url"]
    assert len(_logo_files(root)) == 1


def test_update_with_new_logo_replaces_old_file(client):
    http, root = client
    row = _create(http).json()
    old_file = _logo_files(root)[0]
    res = http.put(
        f"{ADMIN_URL}/{row['id']}",
        data={"name": "Acme"},
        files={"logo": ("new.png", _png(color=(0, 0, 255, 255)), "image/png")},
    )
    assert res.status_code == 200, res.text
    files = _logo_files(root)
    assert len(files) == 1 and files[0] != old_file
    assert res.json()["logo_url"].endswith(files[0])


def test_update_with_bad_logo_keeps_old_one(client):
    http, root = client
    row = _create(http).json()
    before = _logo_files(root)
    res = http.put(f"{ADMIN_URL}/{row['id']}", data={"name": "Acme"}, files={"logo": ("x.svg", SVG, "image/svg+xml")})
    assert res.status_code == 422
    assert _logo_files(root) == before


def test_update_unknown_company_is_404_and_writes_nothing(client):
    http, root = client
    res = http.put(
        f"{ADMIN_URL}/11111111-1111-1111-1111-111111111111",
        data={"name": "Ghost"},
        files={"logo": ("logo.png", _png(), "image/png")},
    )
    assert res.status_code == 404
    assert _logo_files(root) == []


def test_delete_removes_row_and_file(client):
    http, root = client
    row = _create(http).json()
    assert http.delete(f"{ADMIN_URL}/{row['id']}").status_code == 204
    assert _logo_files(root) == []
    assert http.get(PUBLIC_URL).json()["items"] == []
    assert http.get(row["logo_url"]).status_code == 404
    assert http.delete(f"{ADMIN_URL}/{row['id']}").status_code == 404


@pytest.mark.parametrize("filename", ["..%2F..%2Fsecret.png", "logo.svg", "ABC.png", "a" * 32 + ".gif"])
def test_logo_route_rejects_unexpected_filenames(client, filename):
    http, _ = client
    assert http.get(f"/api/v1/trusted-companies/logos/{filename}").status_code == 404


def test_logo_path_only_accepts_server_built_names(tmp_path):
    assert trusted_company_service.logo_path(tmp_path, "../x.png") is None
    assert trusted_company_service.logo_path(tmp_path, "a" * 32 + ".png") is not None
