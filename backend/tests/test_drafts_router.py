"""HTTP-level checks for routers/drafts.py (T3.3): ownership, resume,
answer merging and validation, read-only/expired drafts, candidate
selection (cross-draft / wrong role / failed QC rejected), uploads through
process_image_bytes, and owner-only image serving.

project_drafts / image_batches declare JSONB; conftest.py registers a
SQLite compile hook for it, so they are real tables here. Storage goes to a
tmp_path. The rate limiter is off except in the test that checks it.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import CostSetting, CreditTransaction, CreditWallet, ImageBatch, ProjectDraft, User
from app.rate_limit import limiter
from app.schemas.draft import NewSiteAnswers
from app.services import draft_service


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("REDOWEBS_STORAGE_ROOT", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    return tmp_path


@pytest.fixture
def factory(storage):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            CreditWallet.__table__,
            CreditTransaction.__table__,
            CostSetting.__table__,
            ProjectDraft.__table__,
            ImageBatch.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def _get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    yield factory
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def client(factory, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)
    return TestClient(app)


@pytest.fixture
def users(factory):
    with factory() as db:
        me = User(email="me@example.com", is_email_verified=True)
        other = User(email="other@example.com", is_email_verified=True)
        db.add_all([me, other])
        db.commit()
        return me.id, other.id


def _login(user_id):
    app.dependency_overrides[get_current_user] = lambda: types.SimpleNamespace(id=user_id, is_admin=False)


def _png(color=(200, 30, 30)) -> bytes:
    out = BytesIO()
    Image.new("RGB", (64, 64), color).save(out, "PNG")
    return out.getvalue()


def _create(client, user_id, kind="new"):
    _login(user_id)
    resp = client.post("/api/v1/drafts", json={"kind": kind})
    assert resp.status_code == 200, resp.text
    return resp.json()["draft_id"]


def _add_batch(factory, draft_id, user_id, role, candidates, status="succeeded", created_at=None):
    with factory() as db:
        batch = ImageBatch(
            id=uuid.uuid4(), user_id=user_id, draft_id=uuid.UUID(draft_id), role=role, status=status,
            is_free=True, candidates=candidates, created_at=created_at,
        )
        db.add(batch)
        db.commit()
        return batch.id


def _write_candidate(storage, draft_id, name):
    folder = storage / "drafts" / draft_id / "candidates"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(_png())
    return f"candidates/{name}"


# --- create / resume / ownership ---


def test_resume_returns_same_draft(client, users):
    me, _ = users
    first = _create(client, me)
    assert _create(client, me) == first
    # A different kind is a different draft.
    assert _create(client, me, kind="redesign_assets") != first


def test_create_sets_expiry_from_settings(client, users, factory):
    me, _ = users
    with factory() as db:
        db.add(CostSetting(key="draft_expiry_days", value=3))
        db.commit()
    before = datetime.now(timezone.utc)
    _login(me)
    body = client.post("/api/v1/drafts", json={"kind": "new"}).json()
    expires = datetime.fromisoformat(body["expires_at"])
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    assert timedelta(days=3) - timedelta(minutes=1) < expires - before < timedelta(days=3, minutes=1)
    assert "free_batches_left_today" not in body  # R2: no free draft batches
    assert set(body["missing_fields"]) == {"business_name", "industry", "description", "services", "style_card"}


def test_bad_kind_rejected(client, users):
    _login(users[0])
    assert client.post("/api/v1/drafts", json={"kind": "other"}).status_code == 422


def test_other_user_gets_404_everywhere(client, users, storage):
    me, other = users
    draft_id = _create(client, me)
    _login(other)
    assert client.get(f"/api/v1/drafts/{draft_id}").status_code == 404
    assert client.patch(f"/api/v1/drafts/{draft_id}", json={"answers": {"business_name": "X"}}).status_code == 404
    assert client.post(
        f"/api/v1/drafts/{draft_id}/select", json={"role": "logo", "candidate_id": "upload-logo"}
    ).status_code == 404
    assert client.get(f"/api/v1/drafts/{draft_id}/images/upload-logo").status_code == 404
    resp = client.post(
        f"/api/v1/drafts/{draft_id}/upload", data={"role": "logo"}, files={"file": ("a.png", _png(), "image/png")}
    )
    assert resp.status_code == 404
    assert not (storage / "drafts" / draft_id / "uploads").exists()
    assert client.get(f"/api/v1/drafts/{uuid.uuid4()}").status_code == 404


def test_requires_login(client, factory):
    assert client.post("/api/v1/drafts", json={"kind": "new"}).status_code == 401
    assert client.get("/api/v1/drafts/industries").status_code == 401


def test_industries_list(client, users):
    _login(users[0])
    body = client.get("/api/v1/drafts/industries").json()
    cats = {i["key"]: i["category"] for i in body["industries"]}
    assert cats["restaurant_cafe"] == "business"
    assert cats["salon_beauty"] == "service"
    assert cats["photographer"] == "portfolio"
    assert set(cats.values()) <= {"business", "service", "portfolio"}


# --- PATCH merge + validation ---


def test_patch_merges_top_level_keys(client, users):
    me, _ = users
    draft_id = _create(client, me)
    url = f"/api/v1/drafts/{draft_id}"
    assert client.patch(url, json={"answers": {"business_name": "  Bean There ", "industry": "restaurant_cafe"}}).status_code == 200
    resp = client.patch(url, json={"answers": {"services": [{"title": "Coffee"}], "colors": ["#a1b2c3"]}})
    assert resp.status_code == 200
    answers = resp.json()["answers"]
    assert answers["business_name"] == "Bean There"
    assert answers["industry"] == "restaurant_cafe"
    assert answers["services"] == [{"title": "Coffee", "description": None}]
    assert answers["colors"] == ["#A1B2C3"]
    # Replacing a key replaces it whole; null removes it.
    answers = client.patch(url, json={"answers": {"services": [{"title": "Tea"}], "colors": None}}).json()["answers"]
    assert answers["services"] == [{"title": "Tea", "description": None}]
    assert "colors" not in answers
    assert client.get(url).json()["answers"]["business_name"] == "Bean There"


@pytest.mark.parametrize(
    "partial",
    [
        {"colors": ["#12345"]},
        {"colors": ["red"]},
        {"colors": ["#111111", "#222222", "#333333", "#444444"]},
        {"services": [{"title": f"S{i}"} for i in range(9)]},
        {"services": [{"title": "x" * 81}]},
        {"business_name": "x" * 121},
        {"description": "x" * 501},
        {"style_card": "retro"},
        {"pages": ["about", "blog"]},
        {"goal": "sell"},
        {"industry": "not-a-real-one"},
        {"domain": "https://example.com/about"},
        {"domain": "localhost"},
        {"contact": {"email": "nope"}},
        {"contact": {"social_links": ["javascript:alert(1)"]}},
        {"unknown_key": 1},
    ],
)
def test_patch_rejects_invalid_answers(client, users, partial):
    draft_id = _create(client, users[0])
    resp = client.patch(f"/api/v1/drafts/{draft_id}", json={"answers": partial})
    assert resp.status_code == 422, partial
    assert client.get(f"/api/v1/drafts/{draft_id}").json()["answers"] == {}


def test_patch_redesign_assets_uses_its_own_model(client, users):
    draft_id = _create(client, users[0], kind="redesign_assets")
    url = f"/api/v1/drafts/{draft_id}"
    assert client.patch(url, json={"answers": {"business_name": "Acme", "notes": "blue"}}).status_code == 200
    assert client.patch(url, json={"answers": {"style_card": "bold"}}).status_code == 422
    assert client.get(url).json()["missing_fields"] == []


def test_new_site_answers_completeness():
    answers = NewSiteAnswers(business_name="A", industry="freelancer", description="d")
    assert answers.missing_fields() == ["services", "style_card"]
    complete = NewSiteAnswers(
        business_name="A", industry="freelancer", description="d", services=[{"title": "x"}], style_card="modern",
        domain="WWW.Example.com.",
    )
    assert complete.is_complete()
    assert complete.domain == "www.example.com"


# --- submitted / expired ---


def test_submitted_draft_is_read_only(client, users, factory):
    me, _ = users
    draft_id = _create(client, me)
    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        draft.submitted_project_id = uuid.uuid4()
        db.commit()
    url = f"/api/v1/drafts/{draft_id}"
    assert client.get(url).status_code == 200
    assert client.patch(url, json={"answers": {"business_name": "X"}}).status_code == 409
    assert client.post(f"{url}/select", json={"role": "logo", "candidate_id": "upload-logo"}).status_code == 409
    resp = client.post(f"{url}/upload", data={"role": "logo"}, files={"file": ("a.png", _png(), "image/png")})
    assert resp.status_code == 409
    # Starting again makes a fresh draft.
    assert _create(client, me) != draft_id


def test_expired_draft_410_then_reset_on_resume(client, users, factory, storage):
    me, _ = users
    draft_id = _create(client, me)
    url = f"/api/v1/drafts/{draft_id}"
    client.patch(url, json={"answers": {"business_name": "Old"}})
    _write_candidate(storage, draft_id, "logo-x-1.png")
    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        draft.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        draft.selected_logo = "candidates/logo-x-1.png"
        db.commit()
    assert client.get(url).status_code == 410
    assert client.patch(url, json={"answers": {"business_name": "X"}}).status_code == 410

    body = client.post("/api/v1/drafts", json={"kind": "new"}).json()
    assert body["draft_id"] == draft_id
    assert body["answers"] == {}
    assert body["selected_logo"] is None
    assert not (storage / "drafts" / draft_id).exists()
    assert client.get(url).status_code == 200


def test_reset_hides_old_batches(client, users, factory, storage):
    me, _ = users
    draft_id = _create(client, me)
    url = f"/api/v1/drafts/{draft_id}"
    now = datetime.now(timezone.utc)
    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        draft.created_at = now - timedelta(hours=3)
        db.commit()
    old_path = _write_candidate(storage, draft_id, "logo-old-1.png")
    _add_batch(
        factory, draft_id, me, "logo", [{"id": "old1", "path": old_path, "qc": {}, "passed": True}],
        created_at=now - timedelta(hours=2),
    )
    body = client.get(url).json()
    assert [b["passed_count"] for b in body["batches"]] == [1]

    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        draft.expires_at = now - timedelta(minutes=1)
        db.commit()
    body = client.post("/api/v1/drafts", json={"kind": "new"}).json()
    assert body["draft_id"] == draft_id
    assert body["batches"] == []

    # Even if the old file were back on disk, the old candidate is not selectable/servable.
    _write_candidate(storage, draft_id, "logo-old-1.png")
    assert client.post(f"{url}/select", json={"role": "logo", "candidate_id": "old1"}).status_code == 404
    assert client.get(f"{url}/images/old1").status_code == 404

    # A batch from the new lifecycle (server-default created_at) is visible.
    new_path = _write_candidate(storage, draft_id, "logo-new-1.png")
    _add_batch(factory, draft_id, me, "logo", [{"id": "new1", "path": new_path, "qc": {}, "passed": True}])
    assert [b["passed_count"] for b in client.get(url).json()["batches"]] == [1]
    assert client.post(f"{url}/select", json={"role": "logo", "candidate_id": "new1"}).status_code == 200


def test_upload_is_rate_limited(client, users, monkeypatch):
    from app.config import get_settings

    assert get_settings().rate_limit_draft_upload == "20/minute"
    draft_id = _create(client, users[0])
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    try:
        url = f"/api/v1/drafts/{draft_id}/upload"
        codes = [client.post(url, data={"role": "logo"}).status_code for _ in range(21)]
    finally:
        limiter.reset()
    assert codes[:20] == [422] * 20
    assert codes[20] == 429


# --- select ---


def test_select_candidate_happy_path_and_serve(client, users, factory, storage):
    me, _ = users
    draft_id = _create(client, me)
    path = _write_candidate(storage, draft_id, "logo-b1-1.png")
    _add_batch(factory, draft_id, me, "logo", [{"id": "c1", "path": path, "qc": {}, "passed": True}])
    resp = client.post(f"/api/v1/drafts/{draft_id}/select", json={"role": "logo", "candidate_id": "c1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["selected_logo"] == path
    assert body["selected_logo_id"] == "c1"
    assert body["batches"][0]["passed_count"] == 1

    img = client.get(f"/api/v1/drafts/{draft_id}/images/c1")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"
    assert img.content == _png()


def test_select_rejects_other_draft_wrong_role_failed_qc_and_unfinished(client, users, factory, storage):
    me, other = users
    mine = _create(client, me)
    theirs = _create(client, other)
    their_path = _write_candidate(storage, theirs, "logo-t-1.png")
    _add_batch(factory, theirs, other, "logo", [{"id": "theirs1", "path": their_path, "qc": {}, "passed": True}])
    # My own second draft (other kind) also doesn't count.
    _login(me)
    my_other = _create(client, me, kind="redesign_assets")
    p = _write_candidate(storage, my_other, "logo-o-1.png")
    _add_batch(factory, my_other, me, "logo", [{"id": "otherkind1", "path": p, "qc": {}, "passed": True}])

    hero = _write_candidate(storage, mine, "hero-h-1.png")
    failed = _write_candidate(storage, mine, "logo-f-1.png")
    queued = _write_candidate(storage, mine, "logo-q-1.png")
    _add_batch(factory, mine, me, "hero", [{"id": "hero1", "path": hero, "qc": {}, "passed": True}])
    _add_batch(factory, mine, me, "logo", [{"id": "bad1", "path": failed, "qc": {}, "passed": False}])
    _add_batch(factory, mine, me, "logo", [{"id": "q1", "path": queued, "qc": {}, "passed": True}], status="running")

    _login(me)
    url = f"/api/v1/drafts/{mine}/select"
    for cid in ("theirs1", "otherkind1", "hero1", "bad1", "q1", "upload-logo"):
        assert client.post(url, json={"role": "logo", "candidate_id": cid}).status_code == 404, cid
        if cid != "hero1":
            assert client.get(f"/api/v1/drafts/{mine}/images/{cid}").status_code == 404, cid
    assert client.get(f"/api/v1/drafts/{mine}").json()["selected_logo"] is None
    # The hero one is fine for the hero role.
    assert client.post(url, json={"role": "hero", "candidate_id": "hero1"}).status_code == 200


def test_path_traversal_in_candidate_rejected(client, users, factory, storage):
    me, _ = users
    draft_id = _create(client, me)
    secret = storage / "drafts" / "secret.png"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_bytes(_png())
    # A batch row whose stored path escapes the draft folder (or the candidates dir).
    _add_batch(
        factory, draft_id, me, "logo",
        [
            {"id": "evil1", "path": "../secret.png", "qc": {}, "passed": True},
            {"id": "evil2", "path": "uploads/../../secret.png", "qc": {}, "passed": True},
            {"id": "evil3", "path": str(secret), "qc": {}, "passed": True},
        ],
    )
    for cid in ("evil1", "evil2", "evil3"):
        assert client.post(
            f"/api/v1/drafts/{draft_id}/select", json={"role": "logo", "candidate_id": cid}
        ).status_code == 404
        assert client.get(f"/api/v1/drafts/{draft_id}/images/{cid}").status_code == 404
    for cid in ("..%2Fsecret.png", "...", "a.b", "x" * 65):
        assert client.get(f"/api/v1/drafts/{draft_id}/images/{cid}").status_code in (404, 422)
        assert client.post(
            f"/api/v1/drafts/{draft_id}/select", json={"role": "logo", "candidate_id": cid}
        ).status_code in (404, 422)


def test_resolve_in_draft_unit(storage):
    did = uuid.uuid4()
    for bad in ("../x.png", "/etc/x.png", "C:\\x.png", "candidates/../../x.png", "candidates/x.svg", ""):
        with pytest.raises(draft_service.CandidateNotFoundError):
            draft_service.resolve_in_draft(did, bad, subdir="candidates")
    with pytest.raises(draft_service.CandidateNotFoundError):
        draft_service.resolve_in_draft(did, "uploads/brand-logo.png", subdir="candidates")
    ok = draft_service.resolve_in_draft(did, "candidates/logo-1.png", subdir="candidates")
    assert ok.parent.name == "candidates" and ok.parent.parent.name == str(did)


# --- upload ---


def test_upload_reencodes_selects_and_serves_owner_only(client, users, storage, monkeypatch):
    me, other = users
    draft_id = _create(client, me)
    calls = []
    real = draft_service.brand_assets_service.process_image_bytes

    def _spy(data, role, **kw):
        calls.append((role, kw))
        return real(data, role, **kw)

    monkeypatch.setattr("app.routers.drafts.brand_assets_service.process_image_bytes", _spy)
    resp = client.post(
        f"/api/v1/drafts/{draft_id}/upload",
        data={"role": "hero"},
        files={"file": ("../../evil name.png", _png(), "image/png")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["selected_hero"] == "uploads/brand-hero.png"
    assert body["selected_hero_id"] == "upload-hero"
    assert calls == [("hero", {"max_bytes": 5 * 1024 * 1024, "max_side": 2560})]
    assert (storage / "drafts" / draft_id / "uploads" / "brand-hero.png").is_file()
    assert sorted(p.name for p in (storage / "drafts" / draft_id).rglob("*") if p.is_file()) == ["brand-hero.png"]

    assert client.get(f"/api/v1/drafts/{draft_id}/images/upload-hero").status_code == 200
    _login(other)
    assert client.get(f"/api/v1/drafts/{draft_id}/images/upload-hero").status_code == 404
    _login(me)
    # Going back to the upload after picking something else works by id.
    assert client.post(
        f"/api/v1/drafts/{draft_id}/select", json={"role": "hero", "candidate_id": "upload-hero"}
    ).status_code == 200


def test_upload_rejects_svg_and_bad_role(client, users, storage):
    draft_id = _create(client, users[0])
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    url = f"/api/v1/drafts/{draft_id}/upload"
    resp = client.post(url, data={"role": "logo"}, files={"file": ("logo.svg", svg, "image/svg+xml")})
    assert resp.status_code == 422
    assert not (storage / "drafts" / draft_id / "uploads").exists()
    assert client.post(url, data={"role": "section"}, files={"file": ("a.png", _png(), "image/png")}).status_code == 422
    assert client.post(url, data={"role": "logo"}).status_code == 422
    assert client.get(f"/api/v1/drafts/{draft_id}").json()["selected_logo"] is None


def _upload(client, draft_id, role):
    resp = client.post(
        f"/api/v1/drafts/{draft_id}/upload", data={"role": role}, files={"file": ("a.png", _png(), "image/png")}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- clear selection (T6.8) ---


def test_clear_upload_selection_deletes_file_and_is_idempotent(client, users, storage):
    me, _ = users
    draft_id = _create(client, me)
    _upload(client, draft_id, "logo")
    _upload(client, draft_id, "hero")
    uploads = storage / "drafts" / draft_id / "uploads"

    resp = client.delete(f"/api/v1/drafts/{draft_id}/selection/logo")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["selected_logo"] is None
    assert body["selected_logo_id"] is None
    # The other role is untouched.
    assert body["selected_hero"] == "uploads/brand-hero.png"
    assert body["selected_hero_id"] == "upload-hero"
    assert sorted(p.name for p in uploads.iterdir()) == ["brand-hero.png"]
    # The removed upload can't be served or re-selected any more.
    assert client.get(f"/api/v1/drafts/{draft_id}/images/upload-logo").status_code == 404
    assert client.post(
        f"/api/v1/drafts/{draft_id}/select", json={"role": "logo", "candidate_id": "upload-logo"}
    ).status_code == 404

    # Idempotent: clearing again (and clearing a never-set draft) is a 200 no-op.
    again = client.delete(f"/api/v1/drafts/{draft_id}/selection/logo")
    assert again.status_code == 200
    assert again.json() == body
    fresh = _create(client, me, kind="redesign_assets")
    resp = client.delete(f"/api/v1/drafts/{fresh}/selection/hero")
    assert resp.status_code == 200
    assert resp.json()["selected_hero"] is None
    assert not (storage / "drafts" / fresh).exists()


def test_clear_candidate_selection_keeps_candidate_file(client, users, factory, storage):
    me, _ = users
    draft_id = _create(client, me)
    path = _write_candidate(storage, draft_id, "logo-b1-1.png")
    _add_batch(factory, draft_id, me, "logo", [{"id": "c1", "path": path, "qc": {}, "passed": True}])
    assert client.post(
        f"/api/v1/drafts/{draft_id}/select", json={"role": "logo", "candidate_id": "c1"}
    ).status_code == 200
    resp = client.delete(f"/api/v1/drafts/{draft_id}/selection/logo")
    assert resp.status_code == 200
    assert resp.json()["selected_logo"] is None
    assert (storage / path.replace("candidates/", f"drafts/{draft_id}/candidates/")).is_file()


def test_clear_selection_ownership_submitted_expired_and_bad_role(client, users, factory, storage):
    me, other = users
    draft_id = _create(client, me)
    _upload(client, draft_id, "logo")
    upload = storage / "drafts" / draft_id / "uploads" / "brand-logo.png"
    url = f"/api/v1/drafts/{draft_id}/selection/logo"

    _login(other)
    assert client.delete(url).status_code == 404
    assert client.delete(f"/api/v1/drafts/{uuid.uuid4()}/selection/logo").status_code == 404
    _login(me)
    assert upload.is_file()

    for bad in ("section", "LOGO", "..", "upload-logo"):
        # ".." is normalised by the client to DELETE /drafts/{id}, which has no route (405).
        assert client.delete(f"/api/v1/drafts/{draft_id}/selection/{bad}").status_code in (404, 405, 422), bad
    assert client.delete(f"/api/v1/drafts/{draft_id}/selection/section").status_code == 422
    assert client.get(f"/api/v1/drafts/{draft_id}").json()["selected_logo"] == "uploads/brand-logo.png"

    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        draft.submitted_project_id = uuid.uuid4()
        db.commit()
    assert client.delete(url).status_code == 409
    assert upload.is_file()

    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        draft.submitted_project_id = None
        draft.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert client.delete(url).status_code == 410
    assert upload.is_file()
    with factory() as db:
        assert db.get(ProjectDraft, uuid.UUID(draft_id)).selected_logo == "uploads/brand-logo.png"


def test_cleared_image_is_not_copied_at_submit(client, users, factory, storage):
    me, _ = users
    draft_id = _create(client, me)
    _upload(client, draft_id, "logo")
    _upload(client, draft_id, "hero")
    assert client.delete(f"/api/v1/drafts/{draft_id}/selection/logo").status_code == 200

    project_root = storage / "projects" / str(uuid.uuid4())
    with factory() as db:
        draft = db.get(ProjectDraft, uuid.UUID(draft_id))
        result = draft_service.copy_selection_to_project(draft, project_root)
    assert result["logo"] is None
    assert result["hero"] == "brand_assets/brand-hero.png"
    assert sorted(p.name for p in (project_root / "brand_assets").iterdir()) == ["brand-hero.png"]


def test_clear_selection_is_rate_limited(client, users, monkeypatch):
    draft_id = _create(client, users[0])
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    try:
        url = f"/api/v1/drafts/{draft_id}/selection/logo"
        codes = [client.delete(url).status_code for _ in range(21)]
    finally:
        limiter.reset()
    assert codes[:20] == [200] * 20
    assert codes[20] == 429


def test_upload_too_large_rejected_before_reading(client, users, monkeypatch):
    draft_id = _create(client, users[0])
    monkeypatch.setenv("REDOWEBS_BRAND_ASSET_MAX_BYTES", "1000")
    from app.config import get_settings

    get_settings.cache_clear()
    big = b"x" * (1000 + 1024 * 1024 + 10)
    resp = client.post(
        f"/api/v1/drafts/{draft_id}/upload", data={"role": "logo"}, files={"file": ("a.png", big, "image/png")}
    )
    assert resp.status_code == 413
