"""`pflanzer standard` — firemní standard zadaný předem (design, požadavky, hotový PR).

    pflanzer standard status [--repo CESTA] [--json]
    pflanzer standard set --part kod|design|pozadavky|hotovy-pr --source "odkaz, cesta nebo text"
                          [--repo CESTA]            # `--source nemáme` = poctivé „nemáme“
    pflanzer standard deviation add --slug S --part P --text "…" [--by JMÉNO]
    pflanzer standard deviation list --slug S

Standard žije v `.pflanzer/STANDARD.md` target repa (vytvoří ho `pflanzer init`). Každá ze čtyř
částí má stav vyplněno / nemáme / nevyplněno. Odchylky vítěze od standardu se zapisují do DB
a ukážou se v `SHIP.md`.
"""
from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tool.cli.db import audit, current_actor, transaction  # noqa: E402
from tool.cli.ux import CzechArgumentParser, die, emit, project_not_found_message  # noqa: E402

__all__ = [
    "PARTS", "STANDARD_REL", "read_standard", "set_source", "add_deviation", "list_deviations",
    "missing_parts", "state_line", "render_ship_md", "main",
]

STANDARD_REL = ".pflanzer/STANDARD.md"
PARTS: dict[str, str] = {
    "kod": "Kód",
    "design": "Design",
    "pozadavky": "Požadavky",
    "hotovy-pr": "Hotový PR",
}
VYPLNENO, NEMAME, NEVYPLNENO = "vyplněno", "nemáme", "nevyplněno"
GUIDE_REL = "docs/INTEGRATION_GUIDE.md"

_PART_RE = re.compile(r"<!--\s*part:\s*([a-z-]+)\s*-->")
_SOURCE_RE = re.compile(r"^Zdroj:[ \t]*(.*)$")
_PLACEHOLDER_RE = re.compile(r"<[^<>\n]*doplň[^<>\n]*>", re.IGNORECASE)


def _fold(text: str) -> str:
    """Casefold without diacritics, so `nemáme` == `nemame` == `Nemáme.`."""
    nfd = unicodedata.normalize("NFD", text)
    return "".join(c for c in nfd if not unicodedata.combining(c)).casefold().strip(" .!")


def _is_nemame(value: str) -> bool:
    return _fold(value) == "nemame"


def _split_sections(text: str) -> list[tuple[str | None, list[str]]]:
    """(part key or None, body lines) per `## ` section; the key comes from the HTML comment."""
    sections: list[tuple[str | None, list[str]]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = []
            sections.append((None, current))
            continue
        if current is not None:
            m = _PART_RE.search(line)
            if m and sections[-1][0] is None:
                sections[-1] = (m.group(1), current)
            current.append(line)
    return sections


def _guide_filled(repo: Path) -> bool:
    """INTEGRATION_GUIDE counts as filled when it exists and the doctor check does not fail."""
    if not (repo / GUIDE_REL).is_file() and not (repo / "INTEGRATION_GUIDE.md").is_file():
        return False
    try:
        from tool.cli.doctor import FAIL, check_guide
        return check_guide(repo)["status"] != FAIL
    except Exception:  # noqa: BLE001 — poradní kontrola, soubor existuje
        return True


def _parse_part(key: str, body: list[str], repo: Path) -> dict[str, str]:
    source = ""
    extra: list[str] = []
    for line in body:
        s = line.strip()
        m = _SOURCE_RE.match(s)
        if m and not source:
            source = m.group(1).strip()
            continue
        if not s or s.startswith(">") or s.startswith("<!--"):
            continue
        if _PLACEHOLDER_RE.search(s):
            continue
        extra.append(s)
    placeholder = (not source) or bool(_PLACEHOLDER_RE.search(source))
    if not placeholder and _is_nemame(source):
        return {"state": NEMAME, "source": "nemáme"}
    if key == "kod" and (placeholder or "INTEGRATION_GUIDE" in source):
        if _guide_filled(repo):
            return {"state": VYPLNENO, "source": GUIDE_REL}
        if not extra:
            return {"state": NEVYPLNENO, "source": ""}
    if not placeholder:
        return {"state": VYPLNENO, "source": source}
    if extra:
        return {"state": VYPLNENO, "source": "text v " + STANDARD_REL}
    return {"state": NEVYPLNENO, "source": ""}


def read_standard(repo: Path) -> dict[str, Any]:
    """Per-part `{state, source}` plus `exists`; a missing file means all `nevyplněno`."""
    repo = Path(repo)
    path = repo / STANDARD_REL
    out: dict[str, Any] = {k: {"state": NEVYPLNENO, "source": ""} for k in PARTS}
    out["exists"] = path.is_file()
    if not out["exists"]:
        return out
    text = path.read_text(encoding="utf-8", errors="replace")
    for key, body in _split_sections(text):
        if key in PARTS:
            out[key] = _parse_part(key, body, repo)
    return out


def missing_parts(info: dict[str, Any]) -> list[str]:
    """Part keys still `nevyplněno` (for doctor and SHIP.md)."""
    return [k for k in PARTS if info[k]["state"] == NEVYPLNENO]


def state_line(info: dict[str, Any]) -> str:
    return " · ".join(f"{label}: {info[k]['state']}" for k, label in PARTS.items())


# --------------------------------------------------------------------------
# set
# --------------------------------------------------------------------------


def set_source(repo: Path, part: str, source: str) -> dict[str, Any]:
    """Write the `Zdroj:` line of one part; `nemáme` / `nemame` sets the explicit state."""
    if part not in PARTS:
        raise ValueError(f"Neznámá část ‚{part}‘. Povolené: {', '.join(PARTS)}.")
    value = re.sub(r"\s+", " ", (source or "").strip())
    if not value:
        raise ValueError("Chybí zdroj (--source): odkaz, cesta v repu, text, nebo „nemáme“.")
    if _is_nemame(value):
        value = "nemáme"
    path = Path(repo) / STANDARD_REL
    if not path.is_file():
        raise ValueError(f"Chybí {STANDARD_REL} v {repo}. Vytvoří ho `pflanzer init`.")
    lines = path.read_text(encoding="utf-8").splitlines()
    start = None
    for i, line in enumerate(lines):
        m = _PART_RE.search(line)
        if m and m.group(1) == part:
            start = i
            break
    if start is None:
        raise ValueError(f"V {STANDARD_REL} chybí část ‚{part}‘ (značka `<!-- part: {part} -->`).")
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    new_line = f"Zdroj: {value}"
    for j in range(start + 1, end):
        if _SOURCE_RE.match(lines[j].strip()):
            lines[j] = new_line
            break
    else:
        lines.insert(start + 1, new_line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    info = read_standard(Path(repo))
    return {"part": part, "source": value, "state": info[part]["state"]}


# --------------------------------------------------------------------------
# deviations (DB table standard_deviation)
# --------------------------------------------------------------------------


def _project_id(conn: Any, slug: str) -> int:
    row = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()
    if not row:
        raise ValueError(project_not_found_message(slug))
    return int(row[0])


def add_deviation(slug: str, part: str, text: str, by: str | None = None) -> dict[str, Any]:
    """Record where the winner knowingly deviates from the company standard."""
    if part not in PARTS:
        raise ValueError(f"Neznámá část ‚{part}‘. Povolené: {', '.join(PARTS)}.")
    text_t = re.sub(r"\s+", " ", (text or "").strip())
    if not text_t:
        raise ValueError("Chybí popis odchylky (--text).")
    who = (by or "").strip() or current_actor()
    with transaction() as conn:
        pid = _project_id(conn, slug)
        cur = conn.execute(
            "INSERT INTO standard_deviation (project_id, part, text, added_by) VALUES (?, ?, ?, ?)",
            (pid, part, text_t, who))
        audit(conn, action="standard.deviation_add", target_type="project", target_id=pid,
              payload={"slug": slug, "part": part, "text": text_t, "by": who})
        rid = int(cur.lastrowid or 0)
    return {"id": rid, "slug": slug, "part": part, "text": text_t, "by": who}


def list_deviations(slug: str) -> list[dict[str, Any]]:
    with transaction() as conn:
        pid = _project_id(conn, slug)
        rows = conn.execute(
            "SELECT id, part, text, added_by, added_at FROM standard_deviation "
            "WHERE project_id = ? ORDER BY id", (pid,)).fetchall()
    return [{"id": r[0], "part": r[1], "text": r[2], "by": r[3], "at": r[4]} for r in rows]


def render_ship_md(slug: str, repo: Path | None = None) -> str:
    """SHIP.md section `Firemní standard` (empty string when the repo has no STANDARD.md)."""
    info = read_standard(repo or Path.cwd())
    if not info["exists"]:
        return ""
    lines = ["## Firemní standard", state_line(info)]
    try:
        devs = list_deviations(slug)
    except ValueError:
        devs = []
    if devs:
        lines += [f"- {PARTS.get(d['part'], d['part'])}: {d['text']}" for d in devs]
    else:
        lines.append("Odchylky: žádné zapsané.")
    open_parts = [PARTS[k] for k in missing_parts(info)]
    if open_parts:
        lines.append("Otevřené riziko: nevyplněno " + ", ".join(open_parts)
                     + "; AI tam hádala (`pflanzer standard set`, nebo „nemáme“).")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _cmd_status(args: Any) -> None:
    repo = Path(args.repo).expanduser()
    info = read_standard(repo)
    if args.json:
        emit(info, title="", as_json=True)
        return
    lines = []
    for key, label in PARTS.items():
        p = info[key]
        src = f" — {p['source']}" if p["source"] else ""
        lines.append(f"**{label}**: {p['state']}{src}")
    warnings = [] if info["exists"] else [
        f"{STANDARD_REL} v tomto repu zatím není. Vytvoří ho `pflanzer init`."]
    todo = missing_parts(info)
    nxt = (f'`pflanzer standard set --part {todo[0]} --source "<odkaz, cesta nebo text>"` '
           "(nebo `--source nemáme`)") if todo and info["exists"] else None
    emit(info, title="Firemní standard", lines=lines, next_step=nxt, warnings=warnings)


def _cmd_set(args: Any) -> None:
    out = set_source(Path(args.repo).expanduser(), args.part, args.source)
    emit(out, title=f"Firemní standard — {PARTS[args.part]}: {out['state']}",
         lines=[f"Zdroj: {out['source']}"], next_step="`pflanzer standard status`",
         as_json=args.json)


def _cmd_deviation(args: Any) -> None:
    if args.action == "add":
        out = add_deviation(args.slug, args.part, args.text, args.by)
        emit(out, title=f"Odchylka od standardu zapsána — {args.slug}",
             lines=[f"**{PARTS[out['part']]}**: {out['text']}"],
             next_step=f"`pflanzer standard deviation list --slug {args.slug}`",
             as_json=args.json)
        return
    items = list_deviations(args.slug)
    lines = [f"**{PARTS.get(i['part'], i['part'])}**: {i['text']}"
             + (f" ({i['by']})" if i.get("by") else "") for i in items] or [
        "Zatím nic: žádná odchylka od standardu není zapsaná."]
    emit(items, title=f"Odchylky od firemního standardu — {args.slug}", lines=lines,
         next_step=None if items else
         f'`pflanzer standard deviation add --slug {args.slug} --part design --text "…"`',
         as_json=args.json)


def build_parser() -> CzechArgumentParser:
    p = CzechArgumentParser(prog="pflanzer standard", description=__doc__.split("\n")[0])
    top = p.add_subparsers(dest="group", required=True)
    part_help = "část: " + ", ".join(PARTS)

    st = top.add_parser("status", help="stav čtyř částí standardu")
    st.add_argument("--repo", default=".", help="target repo (výchozí: aktuální složka)")

    se = top.add_parser("set", help="zapsat zdroj jedné části (`nemáme` = poctivé „nemáme“)")
    se.add_argument("--part", required=True, choices=list(PARTS), help=part_help)
    se.add_argument("--source", required=True, help="odkaz, cesta v repu, text, nebo „nemáme“")
    se.add_argument("--repo", default=".", help="target repo (výchozí: aktuální složka)")

    dev = top.add_parser("deviation", help="odchylky vítěze od standardu")
    dev_sub = dev.add_subparsers(dest="action", required=True)
    add = dev_sub.add_parser("add", help="zapsat odchylku")
    add.add_argument("--slug", required=True)
    add.add_argument("--part", required=True, choices=list(PARTS), help=part_help)
    add.add_argument("--text", required=True, help="v čem a proč vítěz odchází od standardu")
    add.add_argument("--by", default=None, help="kdo odchylku potvrzuje (výchozí: git user)")
    lst = dev_sub.add_parser("list", help="vypsat odchylky")
    lst.add_argument("--slug", required=True)

    for sub in (st, se, add, lst):
        sub.add_argument("--json", action="store_true", help="Strojový výstup")
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        if args.group == "status":
            _cmd_status(args)
        elif args.group == "set":
            _cmd_set(args)
        else:
            _cmd_deviation(args)
    except ValueError as exc:
        die(str(exc))


if __name__ == "__main__":
    main()
