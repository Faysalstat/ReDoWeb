"""Admin project search (FR-P2-42): the search term matches the source URL
OR the current blueprint's site_name. Project is Postgres-only, so this tests
the clause builder by compiling it with the postgresql dialect."""

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models import Project
from app.services.admin_analytics_service import _search_filter


def _sql(clause, literal=True) -> str:
    kwargs = {"literal_binds": True} if literal else {}
    # psycopg's pyformat paramstyle doubles literal '%' signs; undo that.
    return str(clause.compile(dialect=postgresql.dialect(), compile_kwargs=kwargs)).replace("%%", "%")


@pytest.mark.parametrize("search", [None, ""])
def test_no_search_means_no_filter(search):
    assert _search_filter(search) is None


def test_search_matches_url_or_current_blueprint_site_name():
    sql = _sql(_search_filter("acme"))
    assert "projects.source_url ILIKE '%acme%'" in sql
    assert " OR " in sql
    assert "EXISTS (SELECT" in sql
    assert "FROM blueprints" in sql
    assert "blueprints.project_id = projects.id" in sql
    assert "blueprints.is_current IS true" in sql
    assert "blueprints.site_name ILIKE '%acme%'" in sql


def test_url_match_is_unchanged_so_redesign_results_only_grow():
    # The URL branch is exactly the old filter; the OR can only add rows.
    clause = _search_filter("acme")
    old = Project.source_url.ilike("%acme%")
    assert _sql(old) in _sql(clause)


def test_exists_is_correlated_not_a_join():
    # Correlated EXISTS: the outer query selects FROM projects only, so a
    # project with several blueprints is never duplicated in rows or count.
    query = select(Project.id).where(_search_filter("acme"))
    sql = _sql(query)
    outer_from = sql.split("WHERE", 1)[0]
    assert "blueprints" not in outer_from
    assert "JOIN" not in sql


def test_search_term_is_bound_not_inlined():
    # Without literal_binds the term travels as a bound parameter.
    compiled = _search_filter("x' OR 1=1 --").compile(dialect=postgresql.dialect())
    assert "x' OR 1=1" not in str(compiled)
    assert "%x' OR 1=1 --%" in compiled.params.values()
