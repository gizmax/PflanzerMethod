"""Warnings about missing path representatives: `decide prep` (silent reps) and the Kickoff
of a throwaway demo with AI standing in for product/design. Warnings only, nothing is blocked."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import bootstrap_project

from tool.cli import session_2
from tool.cli.db import transaction

OWNERS = {"byznys": "Dana Deciderová", "produkt": "Petr Produkt", "design": "Eva Design",
          "vyvoj": "Tomáš Vývoj", "bezpecnost": "Jana Bezpečná", "provoz": "Karel Provoz"}


def _feedback(slug: str, dept: str, by: str) -> None:
    with transaction() as conn:
        vid = conn.execute(
            "SELECT v.id FROM variants v JOIN sessions s ON s.id = v.session_id "
            "JOIN projects p ON p.id = s.project_id WHERE p.slug = ? AND v.name = 'A'",
            (slug,)).fetchone()[0]
        conn.execute(
            "INSERT INTO feedback (variant_id, severity, department, category, score, "
            "rationale, submitted_by) VALUES (?, 'low', ?, 'general', 0.3, 'Drobnost', ?)",
            (vid, dept, by))


def _voted(vote: Any, owners: dict[str, str]) -> str:
    bootstrap_project(slug="warn", path_owners=owners, target_repo_url="https://github.com/o/r")
    vote("warn")
    return "warn"


def test_prep_warns_about_silent_reps(tmp_db: Path, vote: Any) -> None:
    slug = _voted(vote, OWNERS)
    _feedback(slug, "Produkt", "Petr")
    out = session_2.prep(slug)
    names = {r["step"]: r["name"] for r in out["silent_reps"]}
    assert names == {"design": "Eva Design", "vyvoj": "Tomáš Vývoj",
                     "bezpecnost": "Jana Bezpečná", "provoz": "Karel Provoz"}
    _, _, warns, _, _ = session_2._prep_view(out)
    assert len(warns) == 1
    assert warns[0].startswith("Pozor: bez feedbacku zůstává Design (Eva Design)")
    assert "Bezpečnost & právo (Jana Bezpečná), Provoz (Karel Provoz)" in warns[0]
    assert "zapište do rationale" in warns[0]


def test_prep_is_quiet_when_nobody_is_silent(tmp_db: Path, vote: Any) -> None:
    slug = _voted(vote, OWNERS)
    for dept, by in (("Produkt", "Petr"), ("Design", "Eva"), ("Vývoj", "Tomáš"),
                     ("Bezpečnost & právo", "Jana"), ("Provoz", "Karel")):
        _feedback(slug, dept, by)
    out = session_2.prep(slug)
    assert out["silent_reps"] == []
    assert session_2._prep_view(out)[2] == []


def test_prep_does_not_list_ai_stand_ins(tmp_db: Path, vote: Any) -> None:
    slug = _voted(vote, {**OWNERS, "design": "AI", "provoz": "AI:claude"})
    out = session_2.prep(slug)
    assert {r["step"] for r in out["silent_reps"]} == {"produkt", "vyvoj", "bezpecnost"}


def test_kickoff_warns_when_demo_has_ai_product_or_design(tmp_db: Path) -> None:
    out = bootstrap_project(slug="demo-ai", risk_profile="throwaway",
                            path_owners={**OWNERS, "design": "AI"})
    hits = [w for w in out["warnings"] if w.startswith("Ukázka má předvést")]
    assert len(hits) == 1
    assert "Design zastupuje AI" in hits[0] and "Produkt" not in hits[0]
    both = bootstrap_project(slug="demo-ai2", risk_profile="throwaway",
                             path_owners={**OWNERS, "produkt": "AI", "design": "AI:x"})
    msg = next(w for w in both["warnings"] if w.startswith("Ukázka má předvést"))
    assert "Produkt/Design zastupuje AI" in msg


def test_kickoff_quiet_for_humans_and_for_non_demo(tmp_db: Path) -> None:
    human = bootstrap_project(slug="demo-h", risk_profile="throwaway", path_owners=OWNERS)
    assert not any(w.startswith("Ukázka má předvést") for w in human["warnings"])
    other = bootstrap_project(slug="pilot-ai", risk_profile="pilot",
                              path_owners={**OWNERS, "design": "AI"},
                              target_repo_url="https://github.com/o/r")
    assert not any(w.startswith("Ukázka má předvést") for w in other["warnings"])
