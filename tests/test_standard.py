"""Firemní standard: .pflanzer/STANDARD.md, `pflanzer standard`, doctor, prompty, SHIP.md."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import REPO_ROOT, bootstrap_project

from tool.cli import doctor, init, standard
from tool.cli.quick_session import StackProfile, _builder_rules

STANDARD_FILE = Path(".pflanzer") / "STANDARD.md"


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    assert init.init(repo)["ok"]
    return repo


def _states(repo: Path) -> dict[str, str]:
    info = standard.read_standard(repo)
    return {k: info[k]["state"] for k in standard.PARTS}


def test_init_creates_standard_and_never_overwrites(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    path = repo / STANDARD_FILE
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "**Pflanzer Method | pflanzer.cz/method**"
    for key in ("kod", "design", "pozadavky", "hotovy-pr"):
        assert f"<!-- part: {key} -->" in text
    for heading in ("## 1. Kód a frameworky", "## 2. Design", "## 3. Požadavky", "## 4. Hotový PR"):
        assert heading in text
    path.write_text(text + "\nvlastní řádek\n", encoding="utf-8")
    again = init.init(repo, force=True)
    assert again["ok"]
    assert "vlastní řádek" in path.read_text(encoding="utf-8")


def test_missing_file_means_all_unfilled(tmp_path: Path) -> None:
    info = standard.read_standard(tmp_path)
    assert info["exists"] is False
    assert {info[k]["state"] for k in standard.PARTS} == {"nevyplněno"}


def test_three_states_are_parsed(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    assert _states(repo)["design"] == "nevyplněno"
    standard.set_source(repo, "design", "https://example.com/design-manual")
    standard.set_source(repo, "pozadavky", "nemáme")
    states = _states(repo)
    assert states["design"] == "vyplněno"
    assert states["pozadavky"] == "nemáme"
    assert states["hotovy-pr"] == "nevyplněno"
    assert standard.read_standard(repo)["design"]["source"] == "https://example.com/design-manual"
    # vlastní text pod částí bez řádku Zdroj také stačí
    path = repo / STANDARD_FILE
    path.write_text(path.read_text(encoding="utf-8").replace(
        "Zdroj: <doplň>\n\n> Co musí PR splnit",
        "Zdroj: <doplň>\nPR do 400 řádků, testy povinné.\n\n> Co musí PR splnit"),
        encoding="utf-8")
    assert _states(repo)["hotovy-pr"] == "vyplněno"


def test_kod_part_follows_integration_guide(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    assert _states(repo)["kod"] == "nevyplněno"  # šablona průvodce je nevyplněná
    guide = repo / "docs" / "INTEGRATION_GUIDE.md"
    guide.write_text("# Průvodce\n\n## Auth\nOAuth přes Keycloak.\n\n## Testy\npytest.\n",
                     encoding="utf-8")
    assert _states(repo)["kod"] == "vyplněno"
    standard.set_source(repo, "kod", "nemame")
    assert _states(repo)["kod"] == "nemáme"


def test_set_validates_and_normalises(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    with pytest.raises(ValueError, match="Neznámá část"):
        standard.set_source(repo, "barva", "x")
    with pytest.raises(ValueError, match="Chybí zdroj"):
        standard.set_source(repo, "design", "  ")
    out = standard.set_source(repo, "design", "Nemáme.")
    assert out["state"] == "nemáme" and out["source"] == "nemáme"
    with pytest.raises(ValueError, match="pflanzer init"):
        standard.set_source(tmp_path / "prazdny", "design", "x")


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(REPO_ROOT / "tool" / "cli" / "standard.py"), *args],
                          capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})


def test_cli_status_json_and_human(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    r = _run_cli("set", "--repo", str(repo), "--part", "design", "--source", "docs/design.md")
    assert r.returncode == 0, r.stderr
    r = _run_cli("status", "--repo", str(repo), "--json")
    data = json.loads(r.stdout)
    assert data["exists"] is True
    assert data["design"] == {"state": "vyplněno", "source": "docs/design.md"}
    assert data["pozadavky"]["state"] == "nevyplněno"
    r = _run_cli("status", "--repo", str(repo))
    assert r.stdout.startswith("**Pflanzer Method | pflanzer.cz/method**")
    assert "**Design**: vyplněno — docs/design.md" in r.stdout
    assert "pflanzer standard set --part" in r.stdout


def test_doctor_warns_but_never_blocks(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    row = doctor.check_standard(repo)
    assert row["status"] == doctor.WARN
    assert "Kód" in row["detail"] and "Design" in row["detail"]
    assert "pflanzer standard set --part" in row["advice"]
    for part in ("kod", "design", "pozadavky", "hotovy-pr"):
        standard.set_source(repo, part, "nemáme")
    assert doctor.check_standard(repo)["status"] == doctor.OK
    # chybějící soubor: pořád jen ⚠, nikdy ✗
    missing = doctor.check_standard(tmp_path / "nic")
    assert missing["status"] == doctor.WARN
    # throwaway: informativní (✓)
    assert doctor.soften_for_throwaway([missing])[0]["status"] == doctor.OK


def test_doctor_run_checks_has_no_standard_failure(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    rows = doctor.run_checks(repo)
    mine = [r for r in rows if r["check"] == "Firemní standard"]
    assert len(mine) == 1 and mine[0]["status"] == doctor.WARN


def test_builder_rules_mention_standard_only_when_present(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    without = _builder_rules("s", "h", "A", False, stack=StackProfile())
    assert "STANDARD.md" not in without
    _init_repo(tmp_path)
    with_std = _builder_rules("s", "h", "A", False, stack=StackProfile())
    assert ".pflanzer/STANDARD.md" in with_std
    assert with_std.index("CONSTITUTION") < with_std.index("INTEGRATION_GUIDE") \
        < with_std.index("STANDARD.md")


def test_worktree_copies_standard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tool.cli import worktree
    repo = _init_repo(tmp_path / "repo")
    wt = tmp_path / "wt"
    wt.mkdir()
    monkeypatch.chdir(repo)
    copied = worktree._copy_kickoff_inputs("s", [wt])
    assert ".pflanzer/STANDARD.md" in copied
    assert (wt / STANDARD_FILE).is_file()


def test_deviation_roundtrip_and_ship_section(
        tmp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bootstrap_project(slug="std1", risk_profile="throwaway")
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    standard.set_source(repo, "design", "docs/design.md")
    standard.set_source(repo, "pozadavky", "nemáme")
    md = standard.render_ship_md("std1")
    assert "## Firemní standard" in md
    assert "Design: vyplněno · Požadavky: nemáme · Hotový PR: nevyplněno" in md
    assert "Odchylky: žádné zapsané." in md
    assert "Otevřené riziko" in md
    standard.add_deviation("std1", "design", "Vlastní tlačítko, knihovna nemá variantu", by="Petr")
    devs = standard.list_deviations("std1")
    assert [(d["part"], d["by"]) for d in devs] == [("design", "Petr")]
    md = standard.render_ship_md("std1")
    assert "- Design: Vlastní tlačítko, knihovna nemá variantu" in md
    assert "Odchylky: žádné" not in md
    assert len(md.splitlines()) <= 5
    with pytest.raises(ValueError, match="Neznámá část"):
        standard.add_deviation("std1", "barva", "x")
    with pytest.raises(ValueError, match="--text"):
        standard.add_deviation("std1", "design", " ")
    with pytest.raises(ValueError, match="neexistuje"):
        standard.add_deviation("nope", "design", "x")


def test_ship_section_absent_without_standard_file(
        tmp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bootstrap_project(slug="std2", risk_profile="throwaway")
    monkeypatch.chdir(tmp_path)
    assert standard.render_ship_md("std2") == ""
