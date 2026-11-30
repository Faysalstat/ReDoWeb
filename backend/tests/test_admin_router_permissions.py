"""Permission smoke tests for every /api/v1/admin/* route added in this
upgrade -- confirms require_admin's 403 gate actually covers each new
router, without needing a live Postgres (get_current_user is overridden
directly, bypassing the JWT/DB lookup it would otherwise do; the route
handlers themselves are never reached for a 403, so no DB connectivity is
required for this test). This does not test the "admin succeeds" path,
since that would require a live database for these read/write endpoints --
see docs/PROGRESS.md's precedent for admin_analytics_service.get_overview
having no unit test for the same reason (Project.submitted_ip is a
Postgres-only INET column the test suite's SQLite fixture can't compile).
"""

import types

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import get_current_user
from app.main import app

NON_ADMIN_USER = types.SimpleNamespace(id="11111111-1111-1111-1111-111111111111", is_admin=False, is_active=True)

ADMIN_ROUTES = [
    ("GET", "/api/v1/admin/users"),
    ("GET", "/api/v1/admin/users/11111111-1111-1111-1111-111111111111"),
    ("GET", "/api/v1/admin/users/11111111-1111-1111-1111-111111111111/image-runs"),
    ("POST", "/api/v1/admin/users/11111111-1111-1111-1111-111111111111/adjustments"),
    ("GET", "/api/v1/admin/costs/by-model"),
    ("GET", "/api/v1/admin/costs/by-user"),
    ("GET", "/api/v1/admin/costs/by-project"),
    ("GET", "/api/v1/admin/model-pricing"),
    ("PUT", "/api/v1/admin/model-pricing/openai/gpt-4o-mini"),
    ("GET", "/api/v1/admin/model-config/tiers"),
    ("PUT", "/api/v1/admin/model-config/tiers/pro"),
    ("GET", "/api/v1/admin/model-config/vision-model"),
    ("PUT", "/api/v1/admin/model-config/vision-model"),
    ("GET", "/api/v1/admin/model-config/image-model"),
    ("PUT", "/api/v1/admin/model-config/image-model"),
    ("GET", "/api/v1/admin/model-config/image-qc-model"),
    ("PUT", "/api/v1/admin/model-config/image-qc-model"),
    ("GET", "/api/v1/admin/model-config/logo-model"),
    ("PUT", "/api/v1/admin/model-config/logo-model"),
    ("GET", "/api/v1/admin/prompt-templates"),
    ("PATCH", "/api/v1/admin/prompt-templates/business_x_prompt.txt"),
    ("DELETE", "/api/v1/admin/prompt-templates/business_x_prompt.txt"),
    ("GET", "/api/v1/admin/earnings"),
    ("GET", "/api/v1/admin/overview"),
    ("GET", "/api/v1/admin/projects"),
    ("POST", "/api/v1/admin/projects/11111111-1111-1111-1111-111111111111/delete"),
    ("GET", "/api/v1/admin/projects/11111111-1111-1111-1111-111111111111/brand-images"),
    ("GET", "/api/v1/admin/projects/11111111-1111-1111-1111-111111111111/tiers/pro/brand-images/r1-logo-a"),
    ("GET", "/api/v1/admin/cost-gate/threshold"),
    ("PUT", "/api/v1/admin/cost-gate/threshold"),
    ("GET", "/api/v1/admin/cost-gate/usd-per-credit"),
    ("PUT", "/api/v1/admin/cost-gate/usd-per-credit"),
    ("GET", "/api/v1/admin/cost-gate/phase2-settings"),
    ("PUT", "/api/v1/admin/cost-gate/phase2-settings"),
    ("GET", "/api/v1/admin/credit-packs"),
    ("POST", "/api/v1/admin/credit-packs"),
    ("PUT", "/api/v1/admin/credit-packs/11111111-1111-1111-1111-111111111111"),
    ("PATCH", "/api/v1/admin/credit-packs/11111111-1111-1111-1111-111111111111/active"),
    ("GET", "/api/v1/admin/purchases"),
    ("GET", "/api/v1/admin/purchases/11111111-1111-1111-1111-111111111111"),
    ("POST", "/api/v1/admin/purchases/11111111-1111-1111-1111-111111111111/recheck"),
    ("POST", "/api/v1/admin/purchases/11111111-1111-1111-1111-111111111111/take-back"),
    ("POST", "/api/v1/admin/purchases/11111111-1111-1111-1111-111111111111/mark-failed"),
    ("GET", "/api/v1/admin/payments/status"),
    ("GET", "/api/v1/admin/tiers"),
    ("PUT", "/api/v1/admin/tiers/pro"),
    ("PATCH", "/api/v1/admin/tiers/pro/active"),
    ("GET", "/api/v1/admin/trusted-companies"),
    ("POST", "/api/v1/admin/trusted-companies"),
    ("PUT", "/api/v1/admin/trusted-companies/11111111-1111-1111-1111-111111111111"),
    ("DELETE", "/api/v1/admin/trusted-companies/11111111-1111-1111-1111-111111111111"),
]


@pytest.fixture
def client_as_non_admin():
    app.dependency_overrides[get_current_user] = lambda: NON_ADMIN_USER
    client = TestClient(app)
    try:
        yield client
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
def test_admin_route_rejects_non_admin(client_as_non_admin, method, path):
    response = client_as_non_admin.request(method, path, json={})
    assert response.status_code == 403


def test_admin_route_rejects_unauthenticated():
    client = TestClient(app)
    response = client.get("/api/v1/admin/users")
    assert response.status_code == 401
