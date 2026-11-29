"""Report pro vedení: zastoupení kroků cesty a čekání na podpis."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.conftest import bootstrap_project, file_url
from tool.cli import checkpoint, feedback, report
from tool.cli.db import audit, transaction

OWNERS = {"byznys": "Dana Deciderová", "produkt": "Petr Produkt", "design": "AI",
          "vyvoj": "Tomáš Vývoj", "bezpecnost": "Jana Bezpečná", "provoz": "Karel Provoz"}


def _persist_build(slug: str, ts: str) -> None:
    """Zapíše audit zápisu Buildu s pevným časem (jako `session_1.persist`)."""
    with transaction() as conn:
        audit(conn, action="session_1.persist", target_type="session", target_id=1,
              payload={"slug": slug, "variants": ["A"]})
        conn.execute("UPDATE audit_log SET ts = ? WHERE action = 'session_1.persist'", (ts,))


def _set_signed_at(slug: str, window_tracks: tuple[str, ...], ts: str) -> None:
    with transaction() as conn:
        pid = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()[0]
        for t in window_tracks:
            conn.execute("UPDATE triage SET signed_at = ? WHERE project_id = ? AND track = ?",
                         (ts, pid, t))


def _project(bare_repo: Path, slug: str = "cov", **kw: Any) -> str:
    bootstrap_project(slug=slug, path_owners=OWNERS, target_repo_url=file_url(bare_repo), **kw)
    return slug


def test_no_path_owners_says_so(tmp_db: Path, bare_repo: Path) -> None:
    bootstrap_project(slug="bare", target_repo_url=file_url(bare_repo))
    data = report.collect("bare")
    assert data["path_coverage"]["has_owners"] is False
    md = report.render_summary_md(data)
    assert "## Zastoupení cesty\nKroky cesty nejsou v zadání vyplněné." in md


def test_coverage_section_order_and_content(tmp_db: Path, bare_repo: Path) -> None:
    slug = _project(bare_repo)
    data = report.collect(slug)
    cov = data["path_coverage"]
    assert cov["named"] == 6 and cov["total"] == 6 and cov["ai"] == 1
    steps = {s["step"]: s for s in cov["steps"]}
    assert steps["design"]["ai"] is True and steps["design"]["feedback"] is False
    assert steps["byznys"]["feedback"] is None
    assert steps["produkt"]["feedback"] is False          # zatím mlčí
    md = report.render_summary_md(data)
    lines = md.splitlines()
    assert md.index("## Zastoupení cesty") < md.index("## Kdo podepsal")
    assert md.index("## Otevřené připomínky") < md.index("## Zastoupení cesty")
    assert len(lines) <= report.MAX_LINES
    assert "6 ze 6 kroků má jméno" in md and "AI zastupuje 1 krok" in md
    assert "Design AI" in md and "bez feedbacku" in md
    assert "PM" not in md.replace("PdM", "").split()


def test_feedback_and_signature_marked(tmp_db: Path, bare_repo: Path, vote: Any) -> None:
    slug = _project(bare_repo)
    vote(slug)
    feedback.add_feedback(slug=slug, variant="A", role="Produkt", severity="low",
                          text="Drobnost v textu", author="Petr Produkt")
    checkpoint.sign(slug, "zadani", by="Dana Deciderová", note="ok")
    cov = report.collect(slug)["path_coverage"]
    steps = {s["step"]: s for s in cov["steps"]}
    assert steps["produkt"]["feedback"] is True
    assert steps["byznys"]["signed"] is True
    assert steps["provoz"]["signed"] in (False, None)
    assert cov["feedback_given"] == 1
    line = next(x for x in report.render_summary_md(report.collect(slug)).splitlines()
                if x.startswith("Byznys "))
    assert "Byznys Dana Deciderová (podpis)" in line
    assert "Produkt Petr Produkt (feedback" in line


def test_wait_helpers() -> None:
    assert report.signature_wait_h("2026-11-01 10:00:00", "2026-11-01 08:00:00") == 2.0
    assert report.signature_wait_h("2026-11-01 08:00:00", "2026-11-01 10:00:00") == 0.0
    assert report.signature_wait_h("2026-11-01 08:00:00", None) is None
    assert report.signature_wait_h(None, "2026-11-01 08:00:00") is None
    assert report._wait_text(2.0, "Buildu") == "(2 h po Buildu)"
    assert report._wait_text(47.4, "Buildu") == "(47 h po Buildu)"
    assert report._wait_text(72.0, "Go") == "(3 dny po Go)"
    assert report._wait_text(120.0, "Go") == "(5 dní po Go)"
    assert report._wait_text(None, "Go") == ""


def test_signature_wait_after_build(tmp_db: Path, bare_repo: Path) -> None:
    slug = _project(bare_repo, risk_profile="pilot")       # pilot Lean: jedno sloučené okno
    checkpoint.sign(slug, "bezpecnost-provoz", by="Jana Bezpečná", note="ok")
    checkpoint.sign(slug, "zadani", by="Dana Deciderová", note="ok")
    merged = ("security", "legal", "platform")
    # bez zapsaného Buildu se hodnota nevymýšlí
    sigs = {s["window"]: s for s in report.collect(slug)["signatures"]}
    assert sigs["bezpecnost-provoz"]["signature_wait_h"] is None
    assert sigs["bezpecnost-provoz"]["wait_text"] == ""
    _persist_build(slug, "2026-11-01 08:00:00")
    _set_signed_at(slug, merged, "2026-11-01 10:00:00")
    data = report.collect(slug)
    sigs = {s["window"]: s for s in data["signatures"]}
    assert sigs["bezpecnost-provoz"]["signature_wait_h"] == 2.0
    assert sigs["zadani"]["signature_wait_h"] is None       # Zadání bez čekání
    assert "(2 h po Buildu)" in report.render_summary_md(data)
    assert json.loads(json.dumps(data))["signatures"][0].keys() >= {"signature_wait_h"}
    # podpis před Buildem = 0
    _set_signed_at(slug, merged, "2026-10-31 10:00:00")
    sigs = {s["window"]: s for s in report.collect(slug)["signatures"]}
    assert sigs["bezpecnost-provoz"]["signature_wait_h"] == 0.0
    # nad 48 h dny
    _set_signed_at(slug, merged, "2026-11-04 08:00:00")
    assert "(3 dny po Buildu)" in report.render_summary_md(report.collect(slug))


def test_provoz_wait_counts_from_go(tmp_db: Path, bare_repo: Path) -> None:
    slug = _project(bare_repo, risk_profile="production")
    checkpoint.sign(slug, "provoz", by="Karel Provoz", note="ok")
    _set_signed_at(slug, ("platform",), "2026-11-02 12:00:00")
    sigs = {s["window"]: s for s in report._signatures(slug, "2026-11-01 08:00:00",
                                                       "2026-11-02 08:00:00")}
    assert sigs["provoz"]["signature_wait_h"] == 4.0
    assert sigs["provoz"]["wait_text"] == "(4 h po Go)"
    no_go = {s["window"]: s for s in report._signatures(slug, "2026-11-01 08:00:00", None)}
    assert no_go["provoz"]["signature_wait_h"] is None and no_go["provoz"]["wait_text"] == ""
