"""Worktree setup pro Build — `pflanzer worktree setup|verify|…`.

Buildeři kódují **uvnitř target repa** (ne v meta-repu metody), jinak je
reuse z definice 0 %. Worktrees se klonují z originu: co není pushnuté,
ve worktrees nebude (`pflanzer doctor` to hlídá; Kickoff vstupy nepushnuté
v cwd se do worktrees zkopírují, viz `_copy_kickoff_inputs`).

Postup (ADR-0009) + audit 2026-09 (N8, N9, N11, N13, N14):
1. Pro každý repo z `projects.target_repos` (FE / BE / monorepo workspace;
   fallback = jediný `target_repo_url`) cached full clone
   v `<datová složka>/targets/<repo-slug>/` (`pflanzer data`; override: `PFLANZER_TARGETS_DIR`).
2. Worktrees A/B/C (nebo 1× mob, max 5 lidí u monitoru, ADR-0016) per repo, branch `pflanzer/<slug>-<X>` ve
   všech repech. Primární repo: `<targets>/<slug>-<X>`, další repa:
   `<targets>/<slug>-<X>-<role>`.
3. Per worktree git config (`pflanzer.variant/session/builder`) +
   `prepare-commit-msg` hook, který doplní trailery per
   `07-handoff-do-vyvoje.md` § AI code provenance.
4. Data leakage guard (secrets, `.env*`, prod dumpy) + `CLAUDE.md` se sekcí
   „Pflanzer session rules".
5. Package-manager install (JS repa); non-JS repa se instalují lazily v gates.
6. Pre-flight check: `git remote get-url origin` ∈ target repos.

Další příkazy: `guard`, `init-pr` (první PR pilotu = INTEGRATION_GUIDE +
CLAUDE.md), `preview` (draft PR / Playwright záznam per varianta),
`set-session`, `set-url`, `verify`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from tool.cli.db import audit, current_actor, resolve_local_repo_url, transaction  # noqa: E402,F401
from tool.cli.ux import CzechArgumentParser, die, emit, project_not_found_message, tips_for_project  # noqa: E402


def default_targets_dir() -> Path:
    """Cache klonů target repů: `PFLANZER_TARGETS_DIR`, jinak `<DATA_ROOT>/targets`.

    Pod datovou složkou (izolace: jiná DATA_ROOT / PFLANZER_DATA = jiné klony), ne pod
    pevným `~/.pflanzer`.
    """
    from tool.cli import db
    env = os.environ.get("PFLANZER_TARGETS_DIR")
    return (Path(env) if env else db.DATA_ROOT / "targets").expanduser()


TARGETS_CACHE = default_targets_dir()
TEMPLATES_DIR = REPO_ROOT / "tool" / "templates"
CLAUDE_MD_TEMPLATE = TEMPLATES_DIR / "CLAUDE.md.pflanzer.template"
INTEGRATION_GUIDE_TEMPLATE = TEMPLATES_DIR / "INTEGRATION_GUIDE.md.template"
PREVIEWS_DIR = REPO_ROOT / "data" / "previews"
INIT_PR_DIR = REPO_ROOT / "data" / "init-pr"

BRAND_LINE = "Pflanzer Method | pflanzer.cz/method"
PFLANZER_START = "<!-- pflanzer:start -->"
PFLANZER_END = "<!-- pflanzer:end -->"
HOOK_MARKER = "pflanzer-trailers-hook"
HOOK_CORE_NAME = "pflanzer-trailers"

PARALLEL_VARIANTS = ("A", "B", "C")
MOB_VARIANTS = ("mob",)
DEFAULT_BUILDER = "claude-code"
SESSION_VALUES = ("1", "2", "ship")
BE_ROLES = {"be", "backend", "api"}
# Role preference for the "primary" repo (its worktrees keep the historic
# `<slug>-<X>` path that extract.py / handoff_pr.py rely on).
PRIMARY_ROLE_ORDER = ("app", "fe", "web", "ui", "mono", "monorepo", "frontend")


# --------------------------------------------------------------------------
# Target repos (N8): model, parsing, validation
# --------------------------------------------------------------------------


@dataclass
class TargetRepo:
    role: str
    url: str
    branch: str = "main"
    workspace: str | None = None

    @property
    def is_backend(self) -> bool:
        return self.role in BE_ROLES

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"role": self.role, "url": self.url, "branch": self.branch}
        if self.workspace:
            d["workspace"] = self.workspace
        return d


@dataclass
class WorktreeSetup:
    slug: str
    target_repo_url: str
    target_branch: str
    target_clone_path: Path
    worktrees: list[Path]
    package_manager: str | None
    install_results: list[dict[str, Any]]
    mode: str = "parallel"
    repos: list[dict[str, Any]] = field(default_factory=list)
    guard: list[dict[str, Any]] = field(default_factory=list)
    init_missing: list[dict[str, Any]] = field(default_factory=list)
    copied_inputs: list[str] = field(default_factory=list)  # Kickoff soubory zkopírované z cwd
    builder_notes: list[str] = field(default_factory=list)  # odkud je builder pro trailer
    builder: str = ""  # explicitně zadaný `--builder` (prázdný = nezadán)


_REPO_URL_RE = re.compile(
    r"^(?:"
    r"(?:https?|ssh|git)://[^\s/]+/(?:[\w.~%-]+/)+[\w.~%-]+?(?:\.git)?/?"  # scheme URLs
    r"|[\w.-]+@[\w.-]+:(?:[\w.~-]+/)+[\w.-]+?(?:\.git)?/?"                 # scp-like ssh
    r"|file://(?:/[^\s/]+){2,}/?"                                           # local (tests)
    r")$"
)


def validate_repo_url(url: str | None) -> bool:
    """Accept https/ssh/scp-like/file git URLs with at least `<owner>/<repo>`.

    An absolute path to an existing local repo (on-prem mirror, `git remote` set to a
    path) is accepted too — git clones it the same way as `file://`.
    """
    if not url:
        return False
    url = url.strip()
    if url.startswith("/") and Path(url).is_dir():
        return True
    if _REPO_URL_RE.match(url):
        return True
    # relativní existující cesta (`../origin.git`) — po resolvu vůči cwd jako absolutní
    resolved = resolve_local_repo_url(url)
    return bool(resolved and resolved != url and Path(resolved).is_dir())


def _slugify_repo(url: str) -> str:
    """Extract repo slug from git URL.
    https://github.com/foo/bar.git → foo-bar
    git@github.com:foo/bar.git → foo-bar
    """
    m = re.search(r"[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    if not m:
        raise ValueError(f"Cannot extract repo slug from URL: {url}")
    return f"{m.group(1)}-{m.group(2)}".lower()


def _norm_url(u: str) -> str:
    """Normalize a git URL for equality checks (strip .git, ssh → https)."""
    u = u.strip().rstrip("/")
    u = re.sub(r"\.git$", "", u)
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+)$", u)
    if m:
        u = f"https://{m.group(1)}/{m.group(2)}"
    return u.lower()


def _clean_workspace(ws: str | None) -> str | None:
    if not ws:
        return None
    ws = ws.strip().strip("/")
    if ws.startswith("./"):
        ws = ws[2:]
    if not ws:
        return None
    if ".." in Path(ws).parts or Path(ws).is_absolute():
        raise ValueError(f"workspace '{ws}' musí být relativní cesta uvnitř repa (bez '..').")
    return ws


def parse_target_repos_text(text: str) -> list[dict[str, Any]]:
    """Parse the wizard text input `role=url[#branch][:workspace], ...`.

    Examples:
        https://github.com/org/app                       → 1 repo, role app
        fe=https://github.com/org/web#main:apps/web, be=git@github.com:org/api.git#develop
    """
    entries: list[dict[str, Any]] = []
    for chunk in re.split(r"[,\n;]", text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        role = None
        m = re.match(r"^([A-Za-z][\w-]{0,15})\s*=\s*(.+)$", chunk)
        if m:
            role, chunk = m.group(1).lower(), m.group(2).strip()
        branch, workspace = "main", None
        if "#" in chunk:
            url, rest = chunk.split("#", 1)
            b, _, workspace = rest.partition(":")
            branch = b.strip() or "main"
        else:
            url = chunk
            idx = chunk.rfind(":")
            if idx > 0:
                head, tail = chunk[:idx], chunk[idx + 1:]
                if (tail and not tail.startswith("/") and not re.match(r"^\d+(/|$)", tail)
                        and validate_repo_url(head)):
                    url, workspace = head, tail
        entries.append({"role": role, "url": url.strip(), "branch": branch,
                        "workspace": (workspace or "").strip() or None})
    return entries


def normalize_target_repos(
    raw: Any, *, fallback_url: str | None = None, fallback_branch: str | None = None,
) -> list[TargetRepo]:
    """Turn `target_repos` (JSON string / list / wizard text / None) into TargetRepo list.

    Backward compatible: None/empty → `[{"role": "app", "url": fallback_url,
    "branch": fallback_branch}]` (or [] when there is no fallback URL either).
    Raises ValueError with a Czech, actionable message on invalid input.
    """
    items: list[dict[str, Any]]
    if raw is None or (isinstance(raw, str) and not raw.strip()) or raw == []:
        if not fallback_url:
            return []
        items = [{"role": "app", "url": fallback_url, "branch": fallback_branch or "main"}]
    elif isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = parse_target_repos_text(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
    elif isinstance(raw, dict):
        items = [raw]
    elif isinstance(raw, list):
        items = [({"url": x} if isinstance(x, str) else x) for x in raw]
    else:
        raise ValueError(f"target_repos: nepodporovaný formát {type(raw).__name__}")

    repos: list[TargetRepo] = []
    seen_roles: set[str] = set()
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not it.get("url"):
            raise ValueError(f"target_repos[{i}]: chybí 'url' ({it!r}).")
        url = resolve_local_repo_url(str(it["url"]).strip()) or ""
        if not validate_repo_url(url):
            raise ValueError(
                f"target_repos[{i}]: '{url}' není platná git URL "
                "(očekávám https://<host>/<org>/<repo>, git@<host>:<org>/<repo>.git "
                "nebo file:///<cesta>/<repo>)."
            )
        role = str(it.get("role") or ("app" if len(items) == 1 else f"repo{i + 1}")).lower()
        if not re.match(r"^[a-z][\w-]{0,15}$", role):
            raise ValueError(f"target_repos[{i}]: role '{role}' — použijte krátký identifikátor (fe, be, api, app).")
        if role in seen_roles:
            role = f"{role}{i + 1}"
        seen_roles.add(role)
        branch = str(it.get("branch") or fallback_branch or "main").strip()
        repos.append(TargetRepo(role=role, url=url, branch=branch,
                                workspace=_clean_workspace(it.get("workspace"))))
    return repos


def pick_primary(repos: list[TargetRepo], target_repo_url: str | None = None) -> int:
    """Index of the primary repo: the one matching target_repo_url, else by role."""
    if target_repo_url:
        for i, r in enumerate(repos):
            if _norm_url(r.url) == _norm_url(target_repo_url):
                return i
    for role in PRIMARY_ROLE_ORDER:
        for i, r in enumerate(repos):
            if r.role == role:
                return i
    for i, r in enumerate(repos):
        if not r.is_backend:
            return i
    return 0


def load_project(slug: str) -> dict[str, Any]:
    with transaction() as conn:
        row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
    if not row:
        raise ValueError(project_not_found_message(slug))
    return dict(row)


def load_target_repos(slug: str, project: dict[str, Any] | None = None) -> list[TargetRepo]:
    """Target repos of a project, primary first (see `pick_primary`)."""
    proj = project or load_project(slug)
    repos = normalize_target_repos(
        proj.get("target_repos"),
        fallback_url=proj.get("target_repo_url"),
        fallback_branch=proj.get("target_branch") or "main",
    )
    if not repos:
        return []
    idx = pick_primary(repos, proj.get("target_repo_url"))
    return [repos[idx]] + [r for i, r in enumerate(repos) if i != idx]


def worktree_dir(slug: str, variant: str, repo: TargetRepo, primary: bool) -> Path:
    """Primary repo keeps `<slug>-<X>` (extract.py contract); others get `-<role>`."""
    name = f"{slug}-{variant}" if primary else f"{slug}-{variant}-{repo.role}"
    return TARGETS_CACHE / name


def variant_worktrees(slug: str, repos: list[TargetRepo], variant: str) -> list[tuple[TargetRepo, Path]]:
    """All (repo, worktree path) pairs for one variant — pure path computation."""
    return [(r, worktree_dir(slug, variant, r, i == 0)) for i, r in enumerate(repos)]


def variant_label(slug: str, variant: str) -> str:
    return f"{slug}-{variant}"


# --------------------------------------------------------------------------
# Git / process helpers
# --------------------------------------------------------------------------


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 300,
         env: dict[str, str] | None = None) -> tuple[int, str, str]:
    try:
        res = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env={**os.environ, **env} if env else None,
        )
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s: {' '.join(cmd)}"
    return res.returncode, res.stdout, res.stderr


def _git(cwd: Path, *args: str, timeout: int = 120) -> tuple[int, str, str]:
    return _run(["git", *args], cwd=cwd, timeout=timeout)


# GitHub label colours/descriptions: single source for `preview --run` and SHIP.md.
LABEL_COLOR_DEFAULT = "5319E7"
LABEL_COLORS: dict[str, str] = {"ai-generated": "D93F0B"}
LABEL_DESCRIPTIONS: dict[str, str] = {
    "pflanzer": "Vytvořeno metodou Pflanzer Method",
    "ai-generated": "Kód vznikl s pomocí AI (viz AI provenance v PR)",
}


def label_color(label: str) -> str:
    return LABEL_COLORS.get(label, LABEL_COLOR_DEFAULT)


def label_description(label: str) -> str:
    if label.startswith("pflanzer:"):
        return f"Projekt {label.split(':', 1)[1]} (Pflanzer Method)"
    return LABEL_DESCRIPTIONS.get(label, "Pflanzer Method")


def label_create_args(label: str) -> list[str]:
    """`gh label create` without `--force`: an existing label keeps its colour."""
    return ["gh", "label", "create", label, "--color", label_color(label),
            "--description", label_description(label)]


def label_create_shell(label: str) -> str:
    """Copy-paste form for SHIP.md; `|| true` because an existing label is fine."""
    return (f'gh label create "{label}" --color {label_color(label)} '
            f'--description "{label_description(label)}" || true')


def label_create_failed(rc: int, out: str, err: str) -> bool:
    """True when `gh label create` really failed (an already existing label is not a failure)."""
    return rc != 0 and "already exists" not in f"{out}\n{err}".lower()


class GitAccessError(RuntimeError):
    """git clone/fetch of the target repo failed (typically auth); carries a Czech hint."""

    def __init__(self, url: str, detail: str, action: str = "clone") -> None:
        super().__init__(f"git {action} failed: {detail}")
        self.url, self.detail, self.action = url, detail, action

    def human(self) -> str:
        return (f"Nepodařilo se stáhnout target repo `{self.url}` (git {self.action}). "
                f"Nejspíš chybí přihlášení k GitHubu pro git: spusťte `gh auth setup-git` "
                f"(po `gh auth login`), nebo použijte ssh remote (`git@github.com:org/repo.git`) "
                f"a nastavte ho v Kickoffu. Detail gitu: {self.detail[-300:] or 'bez výstupu'}")


def _git_common_dir(repo: Path) -> Path:
    rc, out, err = _git(repo, "rev-parse", "--git-common-dir")
    if rc != 0:
        raise RuntimeError(f"git rev-parse --git-common-dir failed in {repo}: {err.strip()}")
    p = Path(out.strip())
    return p if p.is_absolute() else (repo / p).resolve()


def _ensure_git_identity(clone: Path) -> list[str]:
    """Git identita (user.name / user.email) v klonu z target repa (cwd), pokud tam chybí.

    Bez ní commit varianty padne. Nastaví jen to, co klon nemá; vrací, co nastavil.
    """
    set_keys: list[str] = []
    for key in ("user.name", "user.email"):
        rc, val, _ = _git(clone, "config", "--get", key)
        if rc == 0 and val.strip():
            continue
        rc, src, _ = _git(Path.cwd(), "config", "--get", key)
        if rc == 0 and src.strip():
            _git(clone, "config", key, src.strip())
            set_keys.append(key)
    return set_keys


def _ensure_target_clone(target_repo_url: str, target_branch: str) -> Path:
    """Clone target repo (cached). Returns local path to clone."""
    repo_slug = _slugify_repo(target_repo_url)
    clone_path = TARGETS_CACHE / repo_slug

    if clone_path.exists() and (clone_path / ".git").exists():
        rc, out, err = _run(["git", "fetch", "origin", "--prune"], cwd=clone_path, timeout=120)
        if rc != 0:
            raise GitAccessError(target_repo_url, err.strip(), "fetch")
        return clone_path

    TARGETS_CACHE.mkdir(parents=True, exist_ok=True)
    # Full clone (not --depth=1) — AI needs history for context understanding
    rc, out, err = _run(["git", "clone", target_repo_url, str(clone_path)], timeout=600)
    if rc != 0:
        raise GitAccessError(target_repo_url, err.strip(), "clone")

    rc, out, err = _run(["git", "checkout", target_branch], cwd=clone_path)
    if rc != 0:
        rc, out, _ = _run(["git", "branch", "--show-current"], cwd=clone_path)
        actual_branch = out.strip()
        if actual_branch != target_branch:
            print(f"[warn] target_branch='{target_branch}' not found, using '{actual_branch}'",
                  file=sys.stderr)
    return clone_path


def _resolve_base_ref(clone: Path, branch: str) -> str:
    """Prefer the freshly fetched `origin/<branch>`, then local branch, then HEAD."""
    for candidate in (f"origin/{branch}", branch):
        rc, _, _ = _git(clone, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}")
        if rc == 0:
            return candidate
    print(f"[warn] base '{branch}' nenalezena v {clone}, používám HEAD", file=sys.stderr)
    return "HEAD"


def _add_worktree(clone: Path, wt_path: Path, branch: str, base_ref: str) -> None:
    if wt_path.exists():
        return  # idempotent: reuse existing worktree
    rc, _, _ = _git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if rc == 0:
        rc, out, err = _git(clone, "worktree", "add", str(wt_path), branch)
    else:
        rc, out, err = _git(clone, "worktree", "add", str(wt_path), "-b", branch, base_ref)
    if rc != 0:
        raise RuntimeError(f"git worktree add failed for {wt_path.name}: {err.strip()}")


def _create_worktrees(
    target_clone: Path, slug: str, base_branch: str,
    mode: str = "parallel", *, repo: TargetRepo | None = None, primary: bool = True,
) -> list[Path]:
    """Create worktrees per mode.

    - parallel (default): 3 worktrees A/B/C as siblings.
    - mob (per ADR-0016): 1 worktree '<slug>-mob', single shared branch.
    """
    repo = repo or TargetRepo(role="app", url="", branch=base_branch)
    _git(target_clone, "worktree", "prune")
    base_ref = _resolve_base_ref(target_clone, base_branch)
    worktrees: list[Path] = []
    for variant in (PARALLEL_VARIANTS if mode == "parallel" else MOB_VARIANTS):
        wt_path = worktree_dir(slug, variant, repo, primary)
        _add_worktree(target_clone, wt_path, f"pflanzer/{slug}-{variant}", base_ref)
        worktrees.append(wt_path)
    return worktrees


# --------------------------------------------------------------------------
# Package manager install (JS only; non-JS installs lazily in gates)
# --------------------------------------------------------------------------


def _detect_package_manager(repo_path: Path) -> str | None:
    """Detect from package.json `packageManager` field, then lockfiles."""
    pkg = repo_path / "package.json"
    if not pkg.exists():
        return None
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
        pm = str(data.get("packageManager", ""))
        for name in ("pnpm", "yarn", "npm"):
            if pm.startswith(f"{name}@"):
                return name
    except (json.JSONDecodeError, OSError):
        pass
    if (repo_path / "pnpm-lock.yaml").exists():
        return "pnpm"
    if (repo_path / "yarn.lock").exists():
        return "yarn"
    return "npm"


def _install_cmd(wt: Path, pm: str) -> list[str]:
    has_lock = {
        "pnpm": (wt / "pnpm-lock.yaml").exists(),
        "yarn": (wt / "yarn.lock").exists(),
        "npm": (wt / "package-lock.json").exists() or (wt / "npm-shrinkwrap.json").exists(),
    }[pm]
    # Without a lockfile, don't generate one — it would show up as an
    # untracked file in every variant diff.
    if pm == "pnpm":
        return ["pnpm", "install", "--frozen-lockfile"] if has_lock else ["pnpm", "install", "--no-lockfile"]
    if pm == "yarn":
        return ["yarn", "install", "--frozen-lockfile"] if has_lock else ["yarn", "install"]
    return (["npm", "ci", "--no-audit", "--no-fund"] if has_lock
            else ["npm", "install", "--no-audit", "--no-fund", "--no-package-lock"])


PY_DEV_TOOLS = ("pytest", "ruff")


def _is_python_repo(wt: Path) -> bool:
    return (any((wt / f).exists() for f in ("pyproject.toml", "setup.py", "setup.cfg"))
            or bool(list(wt.glob("requirements*.txt"))))


def _read_pyproject(wt: Path) -> dict[str, Any]:
    try:
        import tomllib
        return tomllib.loads((wt / "pyproject.toml").read_text(encoding="utf-8"))
    except Exception:  # chybí / nečitelné / starý Python bez tomllib
        return {}


def _req_name(spec: str) -> str:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    return m.group(1).lower().replace("_", "-") if m else ""


def _python_declared(wt: Path, data: dict[str, Any]) -> dict[str, Any]:
    """Co repo deklaruje: requirements soubory, extras dev/test, PEP 735 skupiny, runtime deps."""
    proj = data.get("project") or {}
    extras = [e for e in ("dev", "test") if e in (proj.get("optional-dependencies") or {})]
    groups: list[str] = []
    for g in ("dev", "test"):
        for item in (data.get("dependency-groups") or {}).get(g) or []:
            if isinstance(item, str):
                groups.append(item)
    reqs = [f for f in ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt",
                        "dev-requirements.txt", "requirements-test.txt") if (wt / f).is_file()]
    names: set[str] = set()
    for spec in (list(proj.get("dependencies") or []) + groups
                 + [x for e in extras for x in proj["optional-dependencies"][e]]):
        names.add(_req_name(str(spec)))
    for f in reqs:
        try:
            for ln in (wt / f).read_text(encoding="utf-8", errors="replace").splitlines():
                names.add(_req_name(ln.split("#", 1)[0]))
        except OSError:
            pass
    return {"reqs": reqs, "extras": extras, "groups": groups,
            "deps": [str(x) for x in proj.get("dependencies") or []],
            "has_build": bool(data.get("build-system")) or (wt / "setup.py").exists(),
            "names": names}


def _python_tools_used(wt: Path, data: dict[str, Any]) -> list[str]:
    """Dev nástroje, které repo používá (Makefile, pyproject sekce), ale nemusí deklarovat."""
    text = ""
    for f in ("Makefile", "makefile", "pyproject.toml"):
        try:
            text += (wt / f).read_text(encoding="utf-8", errors="replace") + "\n"
        except OSError:
            pass
    tools = data.get("tool") or {}
    return [t for t in PY_DEV_TOOLS
            if t in tools or re.search(rf"(?<![\w-]){t}(?![\w-])", text)]


def _install_python(wt: Path) -> dict[str, Any]:
    """`.venv` ve worktree + deklarované závislosti (best-effort, nic nepadá)."""
    res: dict[str, Any] = {"path": str(wt), "kind": "python"}
    if (wt / ".venv").exists():
        return {**res, "status": "cached"}
    rc, out, err = _run(["python3", "-m", "venv", ".venv"], cwd=wt, timeout=180)
    if rc != 0:
        return {**res, "status": "failed", "cmd": "python3 -m venv .venv",
                "details": (out + err)[-300:]}
    py = str(wt / ".venv" / "bin" / "python")
    pip = [py, "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    data = _read_pyproject(wt)
    decl = _python_declared(wt, data)
    steps: list[list[str]] = []
    for f in decl["reqs"]:
        steps.append([*pip, "-r", f])
    if (wt / "pyproject.toml").exists() or (wt / "setup.py").exists():
        target = "." + (f"[{','.join(decl['extras'])}]" if decl["extras"] else "")
        if decl["extras"] or decl["deps"]:
            steps.append([*pip, "-e", target])
        if decl["groups"]:
            steps.append([*pip, *decl["groups"]])
    used = _python_tools_used(wt, data)
    missing = [t for t in used if t not in decl["names"]]
    if missing:
        steps.append([*pip, *missing])
    for cmd in steps:
        rc, out, err = _run(cmd, cwd=wt, timeout=600)
        if rc != 0 and "-e" in cmd and decl["deps"] and not decl["has_build"]:
            rc, out, err = _run([*pip, *decl["deps"]], cwd=wt, timeout=600)
        if rc != 0:
            return {**res, "status": "failed", "details": (out + err)[-300:],
                    "cmd": ".venv/bin/python -m pip install " + " ".join(cmd[len(pip):])}
    # `pip install -e .` nechá `<pkg>.egg-info/` v repu; do PR nepatří (lokální exclude, nic necommituje).
    for pat in ("*.egg-info/", "/.venv/"):
        try:
            _exclude_locally(wt, pat)
        except (OSError, RuntimeError):  # není git worktree → nic k vyloučení
            pass
    out_res: dict[str, Any] = {**res, "status": "ok", "cmd": "python3 -m venv .venv"}
    if missing:
        out_res["dev_tools_missing"] = missing
    client = _testclient_dep(wt, decl)
    if client:
        # Testovací klient Starletty/FastAPI (httpx / httpx2) — bez něj padá `TestClient` už při
        # importu a builder nemá jak ověřit akceptační testy. Doinstalujeme jako pytest/ruff.
        _run([py, "-m", "pip", "install", "-q", "--disable-pip-version-check", client],
             cwd=wt, timeout=600)
        out_res["testclient_missing"] = client
    return out_res


def _testclient_dep(wt: Path, decl: dict[str, Any]) -> str | None:
    """`httpx` / `httpx2`, pokud FastAPI/Starlette projekt nemá testovací klienta v `.venv`.

    Ověřuje se skutečným importem `starlette.testclient`; hlášku čteme z chyby (nové verze
    Starletty chtějí `httpx2`, starší `httpx`).
    """
    if not ({"fastapi", "starlette"} & set(decl.get("names") or ())):
        return None
    rc, out, err = _run([str(wt / ".venv" / "bin" / "python"), "-c",
                         "import starlette.testclient"], cwd=wt, timeout=60)
    if rc == 0:
        return None
    m = re.search(r"\b(httpx2|httpx)\b", out + err)
    return m.group(1) if m else None


def _testclient_hint(dep: str) -> str:
    return (f'`[dependency-groups] dev = ["pytest", "{dep}"]` nebo extras `dev` v pyproject, '
            f"případně `{dep}` do requirements-dev.txt")


def _install_deps(worktrees: list[Path], pm: str | None) -> list[dict[str, Any]]:
    """Run package-manager install per worktree (best-effort)."""
    results = []
    for w in worktrees:
        if not (w / "package.json").exists():
            if _is_python_repo(w):
                results.append(_install_python(w))
                continue
            results.append({"path": str(w), "status": "skipped",
                            "reason": "non-JS repo (bez package.json) — Maven/Gradle/.NET/Go "
                                      "závislosti se nainstalují lazily v quality gates"})
            continue
        pm_w = pm or _detect_package_manager(w)
        if not pm_w:
            results.append({"path": str(w), "status": "skipped", "reason": "no package manager detected"})
            continue
        if (w / "node_modules").exists():
            results.append({"path": str(w), "status": "cached"})
            continue
        cmd = _install_cmd(w, pm_w)
        rc, out, err = _run(cmd, cwd=w, timeout=600)
        results.append({
            "path": str(w), "status": "ok" if rc == 0 else "failed", "cmd": " ".join(cmd),
            "details": (out + err)[-300:] if rc != 0 else None,
        })
    return results


# --------------------------------------------------------------------------
# Trailers (N11): per-worktree config + prepare-commit-msg hook
# --------------------------------------------------------------------------

HOOK_CORE = f"""#!/bin/sh
# {HOOK_MARKER} v2 — managed by Pflanzer Method (tool/cli/worktree.py).
# Adds commit trailers per docs/methodology/07-handoff-do-vyvoje.md
# (AI code provenance): Pflanzer-Variant, Pflanzer-Session, AI-Assisted.
# Values come from `git config --worktree pflanzer.*`; worktrees without
# them (e.g. the cached clone itself) are left untouched. Idempotent
# (--if-exists doNothing). Never adds Co-Authored-By — AI is never an author.
#
# Usage: {HOOK_CORE_NAME} prepare <msg-file> [<source> [<sha>]]   (prepare-commit-msg)
#        {HOOK_CORE_NAME} commit-msg <msg-file>                    (commit-msg)
# prepare handles -m/-F/amend commits; a plain editor commit (empty source)
# is left to commit-msg, so trailers never pre-fill the editor and an empty
# message still aborts the commit.
mode="$1"; msg_file="$2"; source="$3"
[ -n "$msg_file" ] && [ -f "$msg_file" ] || exit 0
case "$mode" in
  prepare)
    case "$source" in ''|merge|squash) exit 0 ;; esac ;;
  commit-msg)
    git rev-parse -q --verify MERGE_HEAD >/dev/null 2>&1 && exit 0
    grep -v '^#' "$msg_file" | grep -q '[^[:space:]]' || exit 0 ;;
  *) exit 0 ;;
esac
variant=$(git config --get pflanzer.variant 2>/dev/null) || exit 0
[ -n "$variant" ] || exit 0
session=$(git config --get pflanzer.session 2>/dev/null) || session=1
builder=$(git config --get pflanzer.builder 2>/dev/null) || builder=claude-code
set -- --in-place --if-exists doNothing \\
  --trailer "Pflanzer-Variant: $variant" --trailer "Pflanzer-Session: $session"
if [ "$builder" != "manual" ]; then
  set -- "$@" --trailer "AI-Assisted: $builder"
fi
git interpret-trailers "$@" "$msg_file" || exit 0
if [ "$mode" = commit-msg ] && grep -qiE '^co-authored-by:.*(claude|anthropic|copilot|openai|codex|cursor|gpt|gemini)' "$msg_file"; then
  echo "[pflanzer] WARNING: Co-Authored-By trailer za AI — AI není autor; odstraň ho (07-handoff § AI code provenance)." >&2
fi
exit 0
"""


def _hook_wrapper(mode: str) -> str:
    return (
        "#!/bin/sh\n"
        f"# {HOOK_MARKER} — managed by Pflanzer Method (tool/cli/worktree.py).\n"
        f'exec sh "$(dirname "$0")/{HOOK_CORE_NAME}" {mode} "$@"\n'
    )


HOOK_MODES = {"prepare-commit-msg": "prepare", "commit-msg": "commit-msg"}


def _chain_line(hook: str) -> str:
    return (f'sh "$(git rev-parse --git-common-dir)/hooks/{HOOK_CORE_NAME}" '
            f'{HOOK_MODES[hook]} "$@"')


def _chain_help(hooks_path: str | None, existing: list[Path] | None = None) -> str:
    lines = " a ".join(f"`{h}`: `{_chain_line(h)}`" for h in HOOK_MODES)
    if hooks_path:
        return (
            f"Repo má core.hooksPath='{hooks_path}' (husky/lefthook) — Pflanzer hooky "
            f"NEpřepisuji. Zřetězení: husky → do `.husky/<hook>` přidejte řádek ({lines}); "
            "lefthook → v lefthook.yml pod `prepare-commit-msg` / `commit-msg` přidejte "
            f"command `run: sh \"$(git rev-parse --git-common-dir)/hooks/{HOOK_CORE_NAME}\" "
            "prepare {1} {2} {3}` resp. `... commit-msg {1}`."
        )
    names = ", ".join(str(e) for e in (existing or []))
    return (f"Existující hook(y) {names} nejsou od Pflanzeru — NEpřepisuji. Zřetězení: "
            f"na konec přidejte řádek ({lines}).")


def _install_trailer_hook(clone: Path) -> dict[str, Any]:
    """Install trailer hooks into the clone's common hooks dir (shared by worktrees).

    `prepare-commit-msg` covers -m/-F/amend commits (what AI builders use),
    `commit-msg` covers plain editor commits. Foreign hooks and core.hooksPath
    (husky/lefthook) are never overwritten — the result carries chaining help.
    """
    hooks_dir = _git_common_dir(clone) / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    core = hooks_dir / HOOK_CORE_NAME
    if not core.exists() or core.read_text(encoding="utf-8") != HOOK_CORE:
        core.write_text(HOOK_CORE, encoding="utf-8")
    core.chmod(0o755)

    rc, out, _ = _git(clone, "config", "--get", "core.hooksPath")
    hooks_path = out.strip() if rc == 0 else ""
    if hooks_path:
        return {"status": "chain-needed", "hook": str(core), "message": _chain_help(hooks_path)}

    statuses, foreign = [], []
    for hook, mode in HOOK_MODES.items():
        target = hooks_dir / hook
        wrapper = _hook_wrapper(mode)
        if target.exists():
            content = target.read_text(encoding="utf-8", errors="replace")
            if HOOK_MARKER not in content:
                foreign.append(target)
                continue
            if content == wrapper:
                target.chmod(0o755)
                statuses.append("unchanged")
                continue
            statuses.append("updated")
        else:
            statuses.append("installed")
        target.write_text(wrapper, encoding="utf-8")
        target.chmod(0o755)
    if foreign:
        return {"status": "chain-needed", "hook": str(core), "message": _chain_help(None, foreign)}
    status = "installed" if "installed" in statuses else ("updated" if "updated" in statuses else "unchanged")
    return {"status": status, "hook": str(hooks_dir / "prepare-commit-msg")}


def _configure_worktree(clone: Path, wt: Path, *, variant: str, builder: str,
                        session: str | None = None) -> None:
    """Per-worktree trailer values (`git config --worktree pflanzer.*`).

    Session is only initialised (to 1) when unset, so re-running setup never
    moves a worktree back from Rozhodnutí / ship.
    """
    rc, _, err = _git(clone, "config", "extensions.worktreeConfig", "true")
    if rc != 0:
        raise RuntimeError(f"git config extensions.worktreeConfig failed: {err.strip()}")
    _git(wt, "config", "--worktree", "pflanzer.variant", variant)
    _git(wt, "config", "--worktree", "pflanzer.builder", builder)
    if session:
        _git(wt, "config", "--worktree", "pflanzer.session", session)
    else:
        rc, out, _ = _git(wt, "config", "--worktree", "--get", "pflanzer.session")
        if rc != 0 or not out.strip():
            _git(wt, "config", "--worktree", "pflanzer.session", "1")


def _variant_builders(project_id: int) -> dict[str, str]:
    """name → builder from the latest Build variants (if voting already ran)."""
    with transaction() as conn:
        rows = conn.execute(
            "SELECT v.name, v.builder FROM variants v JOIN sessions s ON s.id = v.session_id "
            "WHERE s.project_id = ? AND s.type = 1 ORDER BY v.id",
            (project_id,),
        ).fetchall()
    return {r[0]: r[1] for r in rows}


# --------------------------------------------------------------------------
# CLAUDE.md (N13) — Pflanzer session rules, idempotent marker block
# --------------------------------------------------------------------------


def render_claude_md(*, slug: str | None, variant: str | None = None,
                     branch: str | None = None, workspace: str | None = None) -> str:
    """Render the full CLAUDE.md template. slug=None → generic (for init-pr)."""
    tpl = CLAUDE_MD_TEMPLATE.read_text(encoding="utf-8")
    if slug and variant:
        line = f"Tento worktree: varianta **`{variant}`**, branch `{branch}`."
    else:
        line = ("Aktuální variantu worktree zjistíš přes "
                "`git config --worktree pflanzer.variant` (zapisuje `worktree.py setup`).")
    if workspace:
        line += (f" Monorepo workspace: **`{workspace}`** — pracuj v `{workspace}/`, "
                 "mimo něj jen po domluvě s týmem.")
    return tpl.replace("{{session_line}}", line).replace("{{slug}}", slug or "<slug>")


def _pflanzer_block(full: str) -> str:
    start = full.index(PFLANZER_START)
    end = full.index(PFLANZER_END) + len(PFLANZER_END)
    return full[start:end]


def upsert_claude_md(path: Path, rendered_full: str) -> str:
    """Create CLAUDE.md or insert/replace the marker block. Returns created|appended|updated|unchanged."""
    block = _pflanzer_block(rendered_full)
    if not path.exists():
        path.write_text(rendered_full, encoding="utf-8")
        return "created"
    current = path.read_text(encoding="utf-8")
    if PFLANZER_START in current and PFLANZER_END in current:
        s = current.index(PFLANZER_START)
        e = current.index(PFLANZER_END) + len(PFLANZER_END)
        new = current[:s] + block + current[e:]
        if new == current:
            return "unchanged"
        path.write_text(new, encoding="utf-8")
        return "updated"
    sep = "" if current.endswith("\n\n") else ("\n" if current.endswith("\n") else "\n\n")
    path.write_text(current + sep + f"> {BRAND_LINE}\n\n" + block + "\n", encoding="utf-8")
    return "appended"


def _exclude_locally(clone: Path, pattern: str) -> None:
    """Add a pattern to the shared `info/exclude` (never committed)."""
    excl = _git_common_dir(clone) / "info" / "exclude"
    excl.parent.mkdir(parents=True, exist_ok=True)
    raw = excl.read_text(encoding="utf-8") if excl.exists() else ""
    if pattern not in raw.splitlines():
        prefix = "\n" if raw and not raw.endswith("\n") else ""
        with excl.open("a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{pattern}\n")


def _write_worktree_claude_md(clone: Path, wt: Path, *, slug: str, variant: str,
                              workspace: str | None) -> str:
    """Write CLAUDE.md into a variant worktree without polluting the variant diff.

    New file → excluded via info/exclude; tracked file → `skip-worktree` so the
    appended section never shows in `git status`. The durable version goes to
    the target repo through `init-pr` (N14).
    """
    path = wt / "CLAUDE.md"
    tracked = _git(wt, "ls-files", "--error-unmatch", "CLAUDE.md")[0] == 0
    status = upsert_claude_md(path, render_claude_md(
        slug=slug, variant=variant_label(slug, variant),
        branch=f"pflanzer/{slug}-{variant}", workspace=workspace))
    if tracked:
        _git(wt, "update-index", "--skip-worktree", "CLAUDE.md")
    else:
        _exclude_locally(clone, "/CLAUDE.md")
    return status


# --------------------------------------------------------------------------
# Data leakage guard (N13)
# --------------------------------------------------------------------------

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY")),
    ("api-key-sk", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|\bsk_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("password-assignment", re.compile(
        r"(?i)\bpass(?:word|wd)\s*=\s*['\"]?(?!process\.env|os\.environ|getenv|\$\{|<|\*{3})[^\s'\"<>{}();,]{4,}")),
]
SCAN_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
                  ".next", "target", "vendor", "coverage", "playwright-report", "test-results",
                  ".gradle", ".idea", ".vscode"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tgz",
              ".jar", ".war", ".class", ".so", ".dll", ".exe", ".woff", ".woff2", ".ttf", ".otf",
              ".mp4", ".mov", ".webm", ".lock", ".bin", ".pyc"}
DUMP_LIMITS = {".sql": 1 * 1024 * 1024, ".csv": 5 * 1024 * 1024}
ENV_ALLOWED_SUFFIXES = (".example", ".sample", ".template", ".dist", ".defaults")
GITIGNORE_BLOCK = (
    "\n# Pflanzer session guard: env files never go to git or to AI prompts\n"
    ".env\n.env.*\n!.env.example\n"
)
MAX_SCAN_BYTES = 1024 * 1024


def _is_fixture_path(rel: str) -> bool:
    return any(seg in f"/{rel}" for seg in ("/test/fixtures/", "/tests/fixtures/", "/__fixtures__/"))


def _gitleaks_scan(wt: Path) -> dict[str, Any] | None:
    if not shutil.which("gitleaks"):
        return None
    with tempfile.TemporaryDirectory() as td:
        report = Path(td) / "gitleaks.json"
        rc, out, err = _run(
            ["gitleaks", "detect", "--no-git", "-s", str(wt), "--no-banner", "--exit-code", "0",
             "--report-format", "json", "--report-path", str(report)], timeout=600,
        )
        if rc != 0 or not report.exists():
            return None
        try:
            leaks = json.loads(report.read_text(encoding="utf-8") or "[]") or []
        except json.JSONDecodeError:
            return None
    hits = []
    for lk in leaks:
        f = str(lk.get("File", ""))
        try:
            f = str(Path(f).resolve().relative_to(wt.resolve()))
        except ValueError:
            pass
        if f.split("/")[0] in SCAN_SKIP_DIRS:
            continue
        hits.append(f"{f}:{lk.get('StartLine', '?')} {lk.get('RuleID', '')}")
    return {"engine": "gitleaks", "hits": hits}


def _walk_files(wt: Path):
    for root, dirs, files in os.walk(wt):
        dirs[:] = [d for d in dirs if d not in SCAN_SKIP_DIRS]
        for name in files:
            p = Path(root) / name
            yield p, p.relative_to(wt).as_posix()


def _regex_scan(wt: Path) -> dict[str, Any]:
    hits: list[str] = []
    for p, rel in _walk_files(wt):
        if p.suffix.lower() in BINARY_EXT or p.is_symlink():
            continue
        try:
            if p.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, rx in SECRET_PATTERNS:
                if rx.search(line):
                    hits.append(f"{rel}:{lineno} {name}")
    return {"engine": "regex", "hits": hits}


def check_env_files(wt: Path, *, fix_gitignore: bool = True) -> list[dict[str, str]]:
    """`.env*` must not be tracked and must be ignored; optionally fix .gitignore."""
    rows: list[dict[str, str]] = []
    rc, out, _ = _git(wt, "ls-files", "--", ".env*", "*/.env*")
    tracked = [f for f in out.splitlines() if f and not f.endswith(ENV_ALLOWED_SUFFIXES)]
    rows.append({
        "check": ".env* trackované",
        "status": "FAIL" if tracked else "OK",
        "detail": (f"trackované: {', '.join(tracked[:5])} — `git rm --cached` + rotace secrets"
                   if tracked else "žádný .env* soubor v gitu"),
    })
    not_ignored = [n for n in (".env", ".env.local")
                   if _git(wt, "check-ignore", "-q", "--no-index", n)[0] != 0]
    if not not_ignored:
        rows.append({"check": ".env* v .gitignore", "status": "OK", "detail": ".env i .env.local ignorované"})
        return rows
    detail = f"{', '.join(not_ignored)} nejsou v .gitignore"
    if fix_gitignore:
        # Lokálně do .git/info/exclude (sdílí všechny worktrees, nic necommituje) —
        # builder pak nemá v pracovním stromu cizí necommitnutou změnu .gitignore.
        common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=wt,
                                capture_output=True, text=True).stdout.strip()
        exclude = (Path(common) if Path(common).is_absolute() else wt / common) / "info" / "exclude"
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if "Pflanzer session guard" not in existing:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(existing.rstrip("\n") + "\n" + GITIGNORE_BLOCK, encoding="utf-8")
        detail += " → přidáno do .git/info/exclude (lokálně; do .gitignore ho dejte v `init-pr`)"
        # Doplnění .env* do .gitignore je dobrá praxe, ne varování — jen informace.
        rows.append({"check": ".env* v .gitignore", "status": "OK", "detail": detail,
                     "fixed": "1"})
        return rows
    rows.append({"check": ".env* v .gitignore", "status": "WARN", "detail": detail})
    return rows


def guard_worktree(wt: Path, *, fix_gitignore: bool = True) -> list[dict[str, str]]:
    """Pre-session data leakage checks for one worktree. Returns finding rows."""
    rows: list[dict[str, str]] = []

    # (a) secrets
    scan = _gitleaks_scan(wt) or _regex_scan(wt)
    hits = scan["hits"]
    rows.append({
        "check": f"secrets ({scan['engine']})",
        "status": "FAIL" if hits else "OK",
        "detail": (f"{len(hits)} nález(ů): " + "; ".join(hits[:5]) + (" …" if len(hits) > 5 else ""))
                  if hits else "žádné secret patterny",
    })

    # (b) .env* tracked + ignored
    rows += check_env_files(wt, fix_gitignore=fix_gitignore)

    # (c) prod-looking data dumps
    dumps: list[str] = []
    for p, rel in _walk_files(wt):
        limit = DUMP_LIMITS.get(p.suffix.lower())
        if limit is None or _is_fixture_path(rel):
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > limit:
            dumps.append(f"{rel} ({size / 1024 / 1024:.1f} MB)")
    rows.append({
        "check": "data dumpy (*.sql > 1 MB, *.csv > 5 MB)",
        "status": "WARN" if dumps else "OK",
        "detail": ("vypadá jako prod data: " + "; ".join(dumps[:5]) + " — ověř, že jsou syntetická"
                   if dumps else "žádné velké dumpy mimo test/fixtures"),
    })
    return rows


def _existing_worktrees(slug: str, repos: list[TargetRepo]) -> list[tuple[TargetRepo, str, Path]]:
    out = []
    for variant in PARALLEL_VARIANTS + MOB_VARIANTS:
        for repo, path in variant_worktrees(slug, repos, variant):
            if path.is_dir():
                out.append((repo, variant, path))
    return out


def guard(slug: str, *, fix_gitignore: bool = True) -> list[dict[str, str]]:
    repos = load_target_repos(slug)
    rows: list[dict[str, str]] = []
    wts = _existing_worktrees(slug, repos)
    if not wts:
        raise ValueError(f"Žádné worktrees pro '{slug}' — spusťte `pflanzer worktree setup --slug {slug}`.")
    for repo, variant, path in wts:
        for r in guard_worktree(path, fix_gitignore=fix_gitignore):
            rows.append({"repo": repo.role, "variant": variant, **r})
    return rows


# --------------------------------------------------------------------------
# init-pr (N14) helpers — autodetected INTEGRATION_GUIDE hints
# --------------------------------------------------------------------------

LIB_HINTS: dict[str, str] = {
    # JS/TS
    "react": "UI", "next": "UI", "vue": "UI", "nuxt": "UI", "@angular/core": "UI",
    "svelte": "UI", "@sveltejs/kit": "UI", "vite": "Build",
    "@tanstack/react-query": "Server state", "react-query": "Server state", "swr": "Server state",
    "@reduxjs/toolkit": "Global state", "redux": "Global state", "zustand": "Global state",
    "jotai": "Global state", "mobx": "Global state",
    "react-hook-form": "Formuláře", "formik": "Formuláře", "zod": "Validace", "yup": "Validace",
    "axios": "HTTP / API client", "@trpc/client": "HTTP / API client", "ky": "HTTP / API client",
    "openapi-typescript": "Generated SDK", "@openapitools/openapi-generator-cli": "Generated SDK",
    "orval": "Generated SDK",
    "next-auth": "Auth", "@auth0/auth0-react": "Auth", "@auth0/nextjs-auth0": "Auth",
    "aws-amplify": "Auth", "keycloak-js": "Auth", "@azure/msal-browser": "Auth",
    "tailwindcss": "Styling", "styled-components": "Styling", "@emotion/react": "Styling",
    "@mui/material": "Design system", "@chakra-ui/react": "Design system", "antd": "Design system",
    "launchdarkly-react-client-sdk": "Feature flags", "@unleash/proxy-client-react": "Feature flags",
    "vitest": "Test runner", "jest": "Test runner", "@testing-library/react": "Testy UI",
    "msw": "API mocking", "@playwright/test": "E2E", "cypress": "E2E",
    "pino": "Logger", "winston": "Logger", "@sentry/react": "Observability",
    "@opentelemetry/api": "Observability",
    "prisma": "ORM", "@prisma/client": "ORM", "drizzle-orm": "ORM", "typeorm": "ORM",
    "express": "BE framework", "@nestjs/core": "BE framework", "fastify": "BE framework",
    # Python
    "fastapi": "BE framework", "django": "BE framework", "flask": "BE framework",
    "sqlalchemy": "ORM", "sqlmodel": "ORM", "alembic": "Migrace", "pydantic": "Validace",
    "pytest": "Test runner", "structlog": "Logger",
    # JVM
    "spring-boot-starter-web": "BE framework", "spring-boot-starter-security": "Auth",
    "spring-boot-starter-data-jpa": "ORM", "hibernate-core": "ORM", "flyway-core": "Migrace",
    "liquibase-core": "Migrace", "junit-jupiter": "Test runner", "mockito-core": "Test mocking",
    "springdoc-openapi-starter-webmvc-ui": "OpenAPI",
}


def _read_text(repo: Path, rel: str) -> str | None:
    p = repo / rel
    try:
        return p.read_text(encoding="utf-8", errors="ignore") if p.is_file() else None
    except OSError:
        return None


def detect_stack(repo: Path, workspace: str | None = None) -> dict[str, Any]:
    """Cheap lib-name autodetection from package.json / pyproject / pom / gradle / go.mod / csproj."""
    found: dict[str, list[str]] = {}
    manifests: list[str] = []

    def add(name: str, dep: str) -> None:
        cat = LIB_HINTS.get(dep)
        if cat and dep not in found.setdefault(cat, []):
            found[cat].append(dep)

    roots = [""] + ([workspace] if workspace else [])
    for base in roots:
        pre = f"{base}/" if base else ""
        pkg = _read_text(repo, f"{pre}package.json")
        if pkg:
            manifests.append(f"{pre}package.json")
            try:
                data = json.loads(pkg)
                for key in ("dependencies", "devDependencies", "peerDependencies"):
                    for dep in (data.get(key) or {}):
                        add("js", dep)
                if data.get("workspaces"):
                    found.setdefault("Monorepo", []).append("npm/yarn workspaces")
            except json.JSONDecodeError:
                pass
        for pyfile in (f"{pre}pyproject.toml", f"{pre}requirements.txt"):
            txt = _read_text(repo, pyfile)
            if txt:
                manifests.append(pyfile)
                for dep in re.findall(r"(?im)^[\s\"']*([A-Za-z][\w.-]*)\s*(?:[<>=~!\[;\"',]|$)", txt):
                    add("py", dep.lower())
        for jvm in (f"{pre}pom.xml", f"{pre}build.gradle", f"{pre}build.gradle.kts"):
            txt = _read_text(repo, jvm)
            if txt:
                manifests.append(jvm)
                for dep in set(re.findall(r"<artifactId>([^<]+)</artifactId>", txt)
                               + re.findall(r"[\"'][\w.-]+:([\w.-]+)(?::[^\"']*)?[\"']", txt)):
                    add("jvm", dep)
        gomod = _read_text(repo, f"{pre}go.mod")
        if gomod:
            manifests.append(f"{pre}go.mod")
            mod = re.search(r"(?m)^module\s+(\S+)", gomod)
            found.setdefault("Go module", []).append(mod.group(1) if mod else "?")
    for marker, label in (("pnpm-workspace.yaml", "pnpm workspaces"), ("nx.json", "Nx"),
                          ("turbo.json", "Turborepo"), ("lerna.json", "Lerna")):
        if (repo / marker).exists():
            found.setdefault("Monorepo", []).append(label)
    csproj = [p for p in repo.glob("**/*.csproj") if "node_modules" not in p.parts][:3]
    for p in csproj:
        manifests.append(p.relative_to(repo).as_posix())
        pkgs = re.findall(r'PackageReference\s+Include="([^"]+)"',
                          p.read_text(encoding="utf-8", errors="ignore"))
        if pkgs:
            found.setdefault(".NET packages", []).extend(pkgs[:8])
    pm = _detect_package_manager(repo / workspace if workspace and (repo / workspace / "package.json").exists() else repo)
    return {"manifests": manifests, "package_manager": pm, "libs": found}


def render_integration_guide(repo: Path, *, workspace: str | None, repo_role: str) -> str:
    from tool.cli.init import guide_template_for
    tpl = guide_template_for(repo / workspace if workspace else repo).read_text(encoding="utf-8")
    stack = detect_stack(repo, workspace)
    lines = [f"> {BRAND_LINE}", ""]
    lines.append(tpl.split("\n", 1)[0])  # title line
    lines += ["", "## Autodetekce (Pflanzer `init-pr`, " + date.today().isoformat() + ")", "",
              "> Předvyplněno z manifestů — jen názvy knihoven. Ověřte a doplňte konkrétní",
              "> patterns v sekcích níže (placeholdery `<…>`), pak smaž, co neplatí.", ""]
    lines.append(f"- Repo role: `{repo_role}`")
    if workspace:
        lines.append(f"- **Monorepo workspace pro Pflanzer varianty: `{workspace}`** — "
                     f"kód variant patří do `{workspace}/`.")
    if stack["manifests"]:
        lines.append("- Manifesty: " + ", ".join(f"`{m}`" for m in stack["manifests"]))
    if stack["package_manager"]:
        lines.append(f"- Package manager: `{stack['package_manager']}`")
    for cat, libs in sorted(stack["libs"].items()):
        lines.append(f"- {cat}: " + ", ".join(f"`{x}`" for x in libs))
    if not stack["libs"]:
        lines.append("- _(žádné známé knihovny nedetekovány — vyplňte ručně)_")
    rest = tpl.split("\n", 1)[1] if "\n" in tpl else ""
    return "\n".join(lines) + "\n" + rest


def _init_missing(clone: Path, base_ref: str) -> list[str]:
    """Which AI-readiness files the base branch lacks (N14)."""
    missing = []
    has_guide = any(_git(clone, "cat-file", "-e", f"{base_ref}:{p}")[0] == 0
                    for p in ("docs/INTEGRATION_GUIDE.md", "INTEGRATION_GUIDE.md"))
    if not has_guide:
        missing.append("docs/INTEGRATION_GUIDE.md")
    rc, out, _ = _git(clone, "show", f"{base_ref}:CLAUDE.md")
    if rc != 0 or PFLANZER_START not in out:
        missing.append("CLAUDE.md (Pflanzer sekce)")
    return missing


# --------------------------------------------------------------------------
# setup
# --------------------------------------------------------------------------


def _copy_kickoff_inputs(slug: str, worktrees: list[Path]) -> list[str]:
    """Copy Kickoff inputs from the cwd target repo into worktrees if not yet pushed.

    Worktrees are cloned from origin, so a freshly generated acceptance .feature
    (or an unpushed CONSTITUTION) would otherwise be missing for the AI builder.
    """
    cwd = Path.cwd()
    copied: list[str] = []
    if not (cwd / ".pflanzer").is_dir():
        return copied
    for rel in (f"tests/acceptance/{slug}.feature", ".pflanzer/CONSTITUTION.md",
                ".pflanzer/STANDARD.md", "docs/INTEGRATION_GUIDE.md"):
        src = cwd / rel
        if not src.is_file():
            continue
        for wt in worktrees:
            dst = Path(wt) / rel
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
                if rel not in copied:
                    copied.append(rel)
    return copied


def setup(slug: str, *, install_deps: bool = True, mode: str | None = None,
          run_guard: bool = True, fix_gitignore: bool = True,
          builder: str | None = None) -> WorktreeSetup:
    """Setup worktrees pro Build projektu `slug`.

    Args:
        slug: project slug.
        install_deps: auto npm/pnpm/yarn install per worktree (JS repa).
        mode: 'parallel' (A/B/C) | 'mob' (1 worktree); None → projects.session_mode.
        run_guard: data leakage guard per worktree (N13).
        builder: builder pro trailer `AI-Assisted` (manual | claude-code | …); jinak
            z uložených variant, jinak výchozí `claude-code` s upozorněním.
    """
    if builder is not None:
        builder = builder.strip().lower()
        if not builder:
            raise ValueError("--builder nesmí být prázdný (např. manual, claude-code, cursor).")
    proj = load_project(slug)
    mode = mode or proj.get("session_mode") or "parallel"
    if mode not in ("parallel", "mob"):
        raise ValueError(f"mode must be 'parallel' or 'mob', got '{mode}'")
    repos = load_target_repos(slug, proj)
    if not repos:
        raise ValueError(
            f"Projekt „{slug}“ nemá nastavený target_repo_url / target_repos. "
            "Povinné pro pilot/production. Spusťte `pflanzer init` v target repu "
            "(vyplní .pflanzer/project.toml) a založte projekt znovu přes `/pm start`, "
            "nebo nastavte `projects.target_repos`. Stav projektů: `pflanzer status`; "
            "cesta k DB: `pflanzer db`."
        )

    builders = _variant_builders(int(proj["id"]))
    variants = PARALLEL_VARIANTS if mode == "parallel" else MOB_VARIANTS
    builder_notes: list[str] = []
    if builder:
        builders = {v: builder for v in variants}
        builder_notes.append(
            f"Builder pro trailer: `{builder}` (zadáno `--builder`)."
            + (" Commity bez traileru `AI-Assisted` — kód je psaný ručně." if builder == "manual" else ""))
    elif not builders:
        builder_notes.append(
            f"Builder zatím není zvolen — trailer `AI-Assisted` je předvyplněný na "
            f"`{DEFAULT_BUILDER}`. Píšete kód ručně nebo jiným nástrojem? Nastavte "
            f"`pflanzer worktree setup --slug {slug} --builder manual` (nebo cursor, codex-cli, …); "
            "stejně to opraví `pflanzer record`, jakmile zapíše jiného buildera.")
    repo_results: list[dict[str, Any]] = []
    guard_rows: list[dict[str, str]] = []
    init_missing: list[dict[str, Any]] = []
    copied_inputs: list[str] = []

    for i, repo in enumerate(repos):
        primary = i == 0
        clone = _ensure_target_clone(repo.url, repo.branch)
        _ensure_git_identity(clone)
        wts = _create_worktrees(clone, slug, repo.branch, mode=mode, repo=repo, primary=primary)
        if primary:
            copied_inputs = _copy_kickoff_inputs(slug, wts)
        claude_md: dict[str, str] = {}
        for variant, wt in zip(variants, wts):
            builder = builders.get(variant) or (next(iter(builders.values()), None)
                                                if mode == "mob" else None) or DEFAULT_BUILDER
            _configure_worktree(clone, wt, variant=variant_label(slug, variant), builder=builder)
            if run_guard:
                for r in guard_worktree(wt, fix_gitignore=fix_gitignore):
                    guard_rows.append({"repo": repo.role, "variant": variant, **r})
            claude_md[variant] = _write_worktree_claude_md(
                clone, wt, slug=slug, variant=variant, workspace=repo.workspace)

        pm = _detect_package_manager(clone)
        install_results: list[dict[str, Any]] = []
        if install_deps:
            install_results = _install_deps(wts, pm)
        hook = _install_trailer_hook(clone)  # after install: husky may set core.hooksPath
        missing = _init_missing(clone, _resolve_base_ref(clone, repo.branch))
        if missing:
            init_missing.append({"repo": repo.role, "missing": missing})
        repo_results.append({
            **repo.to_dict(), "primary": primary, "clone_path": str(clone),
            "worktrees": {v: str(w) for v, w in zip(variants, wts)},
            "package_manager": pm, "install_results": install_results,
            "hook": hook, "claude_md": claude_md,
        })

    primary_res = repo_results[0]
    with transaction() as conn:
        audit(
            conn, action="worktree.setup", target_type="project", target_id=int(proj["id"]),
            payload={
                "slug": slug, "mode": mode,
                "target_repo_url": repos[0].url, "target_branch": repos[0].branch,
                "repos": [{"role": r["role"], "url": r["url"], "worktrees": r["worktrees"],
                           "hook": r["hook"]["status"]} for r in repo_results],
                "package_manager": primary_res["package_manager"],
                "install_ok": sum(1 for r in repo_results for x in r["install_results"]
                                  if x["status"] in ("ok", "cached")),
                "guard_findings": sum(1 for g in guard_rows if g["status"] != "OK"),
            },
        )

    return WorktreeSetup(
        slug=slug, target_repo_url=repos[0].url, target_branch=repos[0].branch,
        target_clone_path=Path(primary_res["clone_path"]),
        worktrees=[Path(p) for p in primary_res["worktrees"].values()],
        package_manager=primary_res["package_manager"],
        install_results=primary_res["install_results"],
        mode=mode, repos=repo_results, guard=guard_rows, init_missing=init_missing,
        copied_inputs=copied_inputs, builder_notes=builder_notes,
        builder=(builder or "").strip(),
    )


def sync_builders(slug: str, builders: dict[str, str], target_repo_url: str | None = None
                  ) -> list[str]:
    """Srovná `pflanzer.builder` ve worktrees s buildery zapsanými přes `record`.

    Vrací varování: kde se builder změnil a existující commity už nesou jiný
    trailer `AI-Assisted` (tool historii nepřepisuje; provenance check v Ship to ukáže).
    """
    from tool.cli.extract import locate_worktree
    warnings: list[str] = []
    for name, new in builders.items():
        wt = locate_worktree(slug, name, target_repo_url)
        if wt is None or not new:
            continue
        rc, old, _ = _git(wt, "config", "--worktree", "--get", "pflanzer.builder")
        old = old.strip() if rc == 0 else ""
        if old == new:
            continue
        _git(wt, "config", "--worktree", "pflanzer.builder", new)
        # commity na větvi (mimo origin/*) s trailerem jiným, než odpovídá novému builderu
        rc, log, _ = _git(wt, "log", "HEAD", "--not", "--remotes", "--format=%h\x1f"
                          "%(trailers:key=AI-Assisted,valueonly,separator=%x2C)")
        wrong: list[str] = []
        if rc == 0:
            for line in log.splitlines():
                sha, _, ai = line.partition("\x1f")
                ai = ai.strip()
                if new == "manual" and ai:
                    wrong.append(f"{sha} ({ai})")
                elif new != "manual" and ai != new:
                    wrong.append(f"{sha} ({ai or 'bez traileru'})")
        line = (f"Varianta {name}: builder v trailerech změněn {old or '—'} → {new}; nové commity "
                f"ponesou {'žádný AI-Assisted trailer' if new == 'manual' else 'AI-Assisted: ' + new}.")
        if wrong:
            line += (f" Už existující commity mají jiný trailer ({', '.join(wrong[:5])}"
                     f"{'…' if len(wrong) > 5 else ''}) — tool historii nepřepisuje, provenance "
                     "check v Ship na to upozorní; před Ship je případně přepište "
                     "(`git rebase` s úpravou zprávy).")
        warnings.append(line)
    return warnings


# --------------------------------------------------------------------------
# init-pr (N14)
# --------------------------------------------------------------------------


def init_pr(slug: str) -> list[dict[str, Any]]:
    """First PR of the pilot: INTEGRATION_GUIDE + CLAUDE.md into the target repo(s)."""
    proj = load_project(slug)
    repos = load_target_repos(slug, proj)
    if not repos:
        raise ValueError(f"Project '{slug}' nemá target repo.")
    results = []
    for i, repo in enumerate(repos):
        clone = _ensure_target_clone(repo.url, repo.branch)
        base_ref = _resolve_base_ref(clone, repo.branch)
        missing = _init_missing(clone, base_ref)
        branch = f"pflanzer/{slug}-init"
        res: dict[str, Any] = {"repo": repo.role, "url": repo.url, "missing": missing}
        if not missing:
            res["status"] = "nothing-to-do"
            results.append(res)
            continue
        wt = worktree_dir(slug, "init", repo, i == 0)
        _git(clone, "worktree", "prune")
        _add_worktree(clone, wt, branch, base_ref)
        _configure_worktree(clone, wt, variant=f"{slug}-init", builder="manual", session="1")

        changed: list[str] = []
        guide = wt / "docs" / "INTEGRATION_GUIDE.md"
        if not guide.exists() and not (wt / "INTEGRATION_GUIDE.md").exists():
            guide.parent.mkdir(parents=True, exist_ok=True)
            guide.write_text(render_integration_guide(wt, workspace=repo.workspace, repo_role=repo.role),
                             encoding="utf-8")
            changed.append("docs/INTEGRATION_GUIDE.md")
        if upsert_claude_md(wt / "CLAUDE.md", render_claude_md(slug=None, workspace=repo.workspace)) != "unchanged":
            changed.append("CLAUDE.md")
        env_rows = [r for r in check_env_files(wt, fix_gitignore=True) if r["check"] == ".env* v .gitignore"]
        if env_rows and (env_rows[0]["status"] != "OK" or env_rows[0].get("fixed")):
            changed.append(".gitignore")

        if changed:
            _git(wt, "add", "-f", "--", *changed)
            msg = (
                f"docs({slug}): add AI-readiness context (INTEGRATION_GUIDE + CLAUDE.md)\n\n"
                "First PR of the Pflanzer pilot: repo context for AI builders so the next\n"
                "pilot on this repo starts from a ready baseline.\n\n"
                f"Pflanzer-Variant: {slug}-init\nPflanzer-Session: 1\n"
            )
            rc, out, err = _git(wt, "commit", "-m", msg)
            if rc != 0:
                raise RuntimeError(
                    f"git commit v {wt} selhal: {(err or out).strip()} — "
                    "zkontrolujte `git config user.name` / `user.email` (autor = dev u klávesnice)."
                )
            res["status"] = "committed"
        else:
            res["status"] = "already-on-branch"
        res["changed"] = changed

        body_dir = INIT_PR_DIR / slug
        body_dir.mkdir(parents=True, exist_ok=True)
        body = body_dir / f"{repo.role}-pr-body.md"
        body.write_text(
            f"> {BRAND_LINE}\n\n"
            f"## AI-readiness: INTEGRATION_GUIDE + CLAUDE.md\n\n"
            f"První PR Pflanzer pilotu `{slug}` — trvalý kontext pro AI buildery v tomto repu.\n"
            "Druhý pilot na stejném repu startuje z hotového kontextu.\n\n"
            "- `docs/INTEGRATION_GUIDE.md` — předvyplněno autodetekcí manifestů; "
            "**reviewer doplní placeholdery `<…>`** (auth, API client, logger, flags).\n"
            "- `CLAUDE.md` — sekce „Pflanzer session rules“ (žádná prod data, `.env*` mimo prompt, "
            "trailery, branch naming).\n"
            + ("- `.gitignore` — `.env*` patterny (data leakage guard).\n" if ".gitignore" in changed else "")
            + "\nKód neobsahuje žádnou logiku; merge nemá runtime dopad.\n",
            encoding="utf-8",
        )
        res.update({
            "worktree": str(wt), "branch": branch, "pr_body": str(body),
            "commands": [
                f"git -C {wt} push -u origin {branch}",
                *[f"cd {wt} && {label_create_shell(lb)}" for lb in ("pflanzer", f"pflanzer:{slug}")],
                f"cd {wt} && gh pr create --base {repo.branch} --head {branch} "
                f"--title \"[Pflanzer] {slug}: AI-readiness (INTEGRATION_GUIDE + CLAUDE.md)\" "
                f"--label pflanzer --label \"pflanzer:{slug}\" --body-file {body}",
            ],
        })
        results.append(res)

    with transaction() as conn:
        audit(conn, action="worktree.init_pr", target_type="project", target_id=int(proj["id"]),
              payload={"slug": slug, "results": [{k: r.get(k) for k in ("repo", "status", "missing")}
                                                  for r in results]})
    return results


# --------------------------------------------------------------------------
# set-session / set-url
# --------------------------------------------------------------------------


def set_session(slug: str, session: str, variant: str | None = None) -> list[dict[str, str]]:
    if session not in SESSION_VALUES:
        raise ValueError(f"session musí být jedna z {SESSION_VALUES}, ne '{session}'.")
    repos = load_target_repos(slug)
    out = []
    for repo, v, path in _existing_worktrees(slug, repos):
        if variant and v != variant:
            continue
        rc, _, err = _git(path, "config", "--worktree", "pflanzer.session", session)
        out.append({"repo": repo.role, "variant": v, "path": str(path),
                    "status": "ok" if rc == 0 else f"failed: {err.strip()}"})
    if not out:
        raise ValueError(f"Žádné worktrees pro '{slug}'" + (f" / variantu {variant}" if variant else "") + ".")
    return out


def set_prototype_url(slug: str, variant: str, url: str) -> bool:
    """Write variants.prototype_url for the latest Build row. False = no row yet."""
    with transaction() as conn:
        row = conn.execute(
            "SELECT v.id FROM variants v JOIN sessions s ON s.id = v.session_id "
            "JOIN projects p ON p.id = s.project_id "
            "WHERE p.slug = ? AND s.type = 1 AND v.name = ? ORDER BY v.id DESC LIMIT 1",
            (slug, variant),
        ).fetchone()
        if not row:
            return False
        conn.execute("UPDATE variants SET prototype_url = ? WHERE id = ?", (url, int(row[0])))
        audit(conn, action="variant.prototype_url", target_type="variant", target_id=int(row[0]),
              payload={"slug": slug, "variant": variant, "url": url})
    return True


# --------------------------------------------------------------------------
# preview (N9)
# --------------------------------------------------------------------------


def detect_preview_env(repo: Path) -> list[str]:
    hits = [f for f in ("vercel.json", "netlify.toml") if (repo / f).exists()]
    wf = repo / ".github" / "workflows"
    if wf.is_dir():
        hits += [f".github/workflows/{p.name}" for p in sorted(wf.iterdir())
                 if "preview" in p.name.lower() and p.suffix in (".yml", ".yaml")]
    return hits


def _commits_ahead(wt: Path, base: str) -> int:
    rc, out, _ = _git(wt, "rev-list", "--count", f"{base}..HEAD")
    return int(out.strip()) if rc == 0 and out.strip().isdigit() else 0


def _variants_for_mode(slug: str, repos: list[TargetRepo]) -> list[str]:
    present = {v for _, v, _ in _existing_worktrees(slug, repos)}
    return [v for v in PARALLEL_VARIANTS + MOB_VARIANTS if v in present]


def confirm_preview_push(slug: str, *, assume_yes: bool = False,
                         input_fn: Any = input, isatty: bool | None = None) -> bool:
    """Guard for `preview --run`: it pushes branches, creates labels and draft PRs
    in the customer's remote. Show exactly what will happen and require explicit
    consent (interactive "ano" or `--yes`). Non-interactive without `--yes` = refuse."""
    plan = [r for r in preview_draft_pr(slug, run=False) if r.get("commits_ahead")]
    if not plan:
        return True  # nothing would be pushed; preview_draft_pr skips empty variants
    remotes = sorted({_git(Path(r["worktree"]), "remote", "get-url", "origin")[1].strip()
                      for r in plan})
    print(f"{BRAND_LINE}\n\npreview --run provede v remote target repa:", file=sys.stderr)
    for url in remotes:
        print(f"  remote: {url}", file=sys.stderr)
    for r in plan:
        print(f"  - push `{r['branch']}` ({r['repo']}) + draft PR + labely", file=sys.stderr)
    if assume_yes:
        return True
    if isatty is None:
        isatty = sys.stdin.isatty()
    if not isatty:
        return False
    answer = input_fn("Pokračovat? Napiš 'ano': ").strip().lower()
    return answer in ("ano", "yes", "y", "a")


def preview_draft_pr(slug: str, *, run: bool = False) -> list[dict[str, Any]]:
    repos = load_target_repos(slug)
    proj = load_project(slug)
    builders = _variant_builders(int(proj["id"]))
    results = []
    for variant in _variants_for_mode(slug, repos):
        for idx, (repo, wt) in enumerate(variant_worktrees(slug, repos, variant)):
            if not wt.is_dir():
                continue
            branch = f"pflanzer/{slug}-{variant}"
            base_ref = _resolve_base_ref(wt, repo.branch)
            ahead = _commits_ahead(wt, base_ref)
            builder = builders.get(variant) or DEFAULT_BUILDER
            envs = detect_preview_env(wt)
            body_dir = PREVIEWS_DIR / slug / variant
            body_dir.mkdir(parents=True, exist_ok=True)
            body = body_dir / f"pr-body-{repo.role}.md"
            body.write_text(
                f"> {BRAND_LINE}\n\n"
                f"## Pflanzer preview — `{slug}` varianta {variant} ({repo.role})\n\n"
                "Draft PR jen pro **preview mezi sessions** (non-tech stakeholdeři hodnotí ve "
                "web hubu). Nemergovat — winner jde do prod přes Ship (`/pm ship`) (`handoff_pr.py`).\n\n"
                "## AI provenance\n"
                f"- **Builder**: {builder}\n"
                "- **Model family**: " + ("Claude" if builder == "claude-code" else builder) + "\n"
                f"- **Varianta**: {variant} (branch `{branch}`)\n"
                f"- **U klávesnice**: {_keyboard_line(proj, wt, base_ref)}\n"
                f"- **Decision log**: `.pflanzer/decisions/{slug}.md` "
                "(do repa přibude při Ship, ne dřív)\n",
                encoding="utf-8",
            )
            title = f"[Pflanzer] {slug} variant {variant}" + ("" if idx == 0 else f" ({repo.role})")
            labels = ["pflanzer", f"pflanzer:{slug}"] + (["ai-generated"] if builder != "manual" else [])
            label_args = " ".join(f"--label \"{lb}\"" for lb in labels)
            label_cmds = [label_create_shell(lb) for lb in labels]
            push_cmd = ["git", "-C", str(wt), "push", "-u", "origin", branch]
            pr_cmd = ["gh", "pr", "create", "--draft", "--base", repo.branch, "--head", branch,
                      "--title", title, "--body-file", str(body)]
            for lb in labels:
                pr_cmd += ["--label", lb]
            res: dict[str, Any] = {
                "repo": repo.role, "variant": variant, "branch": branch, "worktree": str(wt),
                "commits_ahead": ahead, "preview_env": envs,
                "commands": [
                    " ".join(push_cmd),
                    *[f"cd {wt} && {c}" for c in label_cmds],
                    f"cd {wt} && gh pr create --draft --base {repo.branch} --head {branch} "
                    f"--title \"{title}\" {label_args} --body-file {body}",
                ],
                "note": (f"Preview env detekováno ({', '.join(envs)}) — preview URL se objeví v PR checks."
                         if envs else "Preview env nedetekováno — PR ukáže jen diff; "
                                      "zvaž `--mode playwright` pro stakeholdery."),
            }
            if ahead == 0:
                res["warning"] = "Varianta nemá žádné commity nad base — PR by byl prázdný."
            if run:
                if ahead == 0:
                    res["status"] = "skipped (no commits)"
                    results.append(res)
                    continue
                if not shutil.which("gh"):
                    res["status"] = ("skipped: GitHub CLI `gh` není na PATH — nainstalujte a přihlaste "
                                     "(`gh auth login`), nebo spusťte vytištěné příkazy ručně")
                    results.append(res)
                    continue
                rc, out, err = _run(push_cmd, timeout=300)
                if rc != 0:
                    res["status"] = f"push failed: {err.strip()[-200:]}"
                    results.append(res)
                    continue
                for lb in labels:  # gh pr create fails on unknown labels; keep existing colours
                    lrc, lout, lerr = _run(label_create_args(lb), cwd=wt, timeout=60)
                    if label_create_failed(lrc, lout, lerr):
                        res.setdefault("warnings", []).append(
                            f"label `{lb}` se nepodařilo vytvořit: {(lerr or lout).strip()[-200:]}")
                rc, out, err = _run(pr_cmd, cwd=wt, timeout=120)
                if rc != 0:
                    res["status"] = f"gh pr create failed: {(err or out).strip()[-300:]}"
                    results.append(res)
                    continue
                pr_url = next((ln for ln in reversed(out.splitlines()) if ln.startswith("http")), out.strip())
                res["pr_url"] = pr_url
                if idx == 0:
                    stored = set_prototype_url(slug, variant, pr_url)
                    res["prototype_url_stored"] = stored
                    if not stored:
                        res["how_to_store"] = (
                            f"Varianta {variant} ještě není v DB (voting neproběhl) — ve vote specu "
                            f"předej `real_urls: {{\"{variant}\": \"{pr_url}\"}}`, nebo po votingu "
                            f"`python tool/cli/worktree.py set-url --slug {slug} --variant {variant} --url {pr_url}`."
                        )
                res["status"] = "created"
            else:
                res["status"] = "dry-run"
                if idx == 0:
                    res["how_to_store"] = (
                        f"Po vytvoření PR: `python tool/cli/worktree.py set-url --slug {slug} "
                        f"--variant {variant} --url <PR URL>` (nebo `real_urls` ve vote specu)."
                    )
            results.append(res)
    return results


PLAYWRIGHT_WRAPPER = """// Generated by Pflanzer Method (worktree.py preview) — local only, not committed.
import {{ defineConfig }} from '@playwright/test';
{base_import}
export default defineConfig({base_arg}{{
  testDir: './{test_dir}',
  use: {{ video: 'on', trace: 'on', screenshot: 'on' }},
}});
"""


def _has_playwright(project_dir: Path) -> bool:
    try:
        data = json.loads((project_dir / "package.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return any("@playwright/test" in (data.get(k) or {}) for k in ("dependencies", "devDependencies"))


def preview_playwright(slug: str) -> list[dict[str, Any]]:
    """Record acceptance runs (html report + trace + video) per variant for stakeholders."""
    repos = load_target_repos(slug)
    primary = repos[0]
    results = []
    for variant in _variants_for_mode(slug, repos):
        wt = worktree_dir(slug, variant, primary, True)
        project_dir = wt / primary.workspace if primary.workspace and (wt / primary.workspace / "package.json").exists() else wt
        spec = project_dir / "tests" / "acceptance" / f"{slug}.spec.ts"
        res: dict[str, Any] = {"variant": variant, "project_dir": str(project_dir)}
        missing = []
        if not _has_playwright(project_dir):
            missing.append("`@playwright/test` v package.json (devDependencies)")
        elif not (project_dir / "node_modules" / "@playwright" / "test").exists():
            missing.append("nainstalované závislosti (`npm ci` / setup bez `--no-install`)")
        if not spec.exists():
            missing.append(f"`tests/acceptance/{slug}.spec.ts` (Playwright převod scénářů z `.feature`)")
        if missing:
            res.update({"status": "missing", "missing": missing,
                        "hint": "Browsery instaluje tým (`npx playwright install chromium`) — Pflanzer je neinstaluje."})
            results.append(res)
            continue
        dest = PREVIEWS_DIR / slug / variant
        if dest.exists():
            shutil.rmtree(dest / "report", ignore_errors=True)
            shutil.rmtree(dest / "test-results", ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        base_cfg = next((c for c in ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs")
                         if (project_dir / c).exists()), None)
        wrapper = project_dir / "pflanzer.preview.config.ts"
        wrapper.write_text(PLAYWRIGHT_WRAPPER.format(
            base_import=f"import base from './{Path(base_cfg).stem}';" if base_cfg else "",
            base_arg="base, " if base_cfg else "", test_dir="tests/acceptance",
        ), encoding="utf-8")
        _exclude_locally(wt, "pflanzer.preview.config.ts")
        cmd = ["npx", "--no-install", "playwright", "test", f"tests/acceptance/{slug}.spec.ts",
               "--config", wrapper.name, "--reporter=html", "--trace", "on",
               "--output", str(dest / "test-results")]
        env = {"PLAYWRIGHT_HTML_OPEN": "never", "PW_TEST_HTML_REPORT_OPEN": "never",
               "PLAYWRIGHT_HTML_OUTPUT_DIR": str(dest / "report"),
               "PLAYWRIGHT_HTML_REPORT": str(dest / "report")}
        rc, out, err = _run(cmd, cwd=project_dir, timeout=1200, env=env)
        local_report = project_dir / "playwright-report"
        if not (dest / "report").exists() and local_report.exists():
            shutil.copytree(local_report, dest / "report", dirs_exist_ok=True)
        res.update({
            "status": "passed" if rc == 0 else "failed",
            "command": " ".join(cmd), "report": str(dest / "report" / "index.html"),
            "artifacts": str(dest / "test-results"),
            "tail": (out + err)[-400:],
        })
        results.append(res)
    return results


# --------------------------------------------------------------------------
# verify (pre-flight, ADR-0009)
# --------------------------------------------------------------------------


def verify_cwd_in_target(slug: str, cwd: Path) -> tuple[bool, str]:
    """Pre-flight check: cwd's git remote must match one of the project's target repos."""
    try:
        repos = load_target_repos(slug)
    except ValueError as exc:
        return False, str(exc)
    if not repos:
        return False, "No target_repo_url for this project"

    rc, out, _ = _run(["git", "remote", "get-url", "origin"], cwd=cwd)
    if rc != 0:
        return False, f"Not in a git repo: {cwd}"
    actual = out.strip()
    if any(_norm_url(actual) == _norm_url(r.url) for r in repos):
        return True, "OK"
    expected = ", ".join(r.url for r in repos)
    return False, (
        f"Wrong repo: cwd remote = {actual}, expected {expected}. "
        "Spusť nejdřív `pflanzer worktree setup --slug X`."
    )


def _verify_next_step(slug: str) -> str:
    """Další krok podle skutečného stavu projektu (po Shipu ne „pokračuj Buildem“)."""
    try:
        from tool.cli.status import project_detail
        return f"{project_detail(slug)['next_step']}"
    except Exception:  # noqa: BLE001 — advisory only
        return f"`/pm status {slug}` — ukáže další krok"


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    esc = [[str(c).replace("|", "\\|") for c in r] for r in rows]
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in esc]
    return "\n".join(out)


def render_guard_table(rows: list[dict[str, str]]) -> str:
    return _md_table(["Repo", "Varianta", "Kontrola", "Stav", "Detail"],
                     [[r["repo"], r["variant"], r["check"], r["status"], r["detail"]] for r in rows])


def _keyboard_name(proj: dict[str, Any]) -> str:
    """Zástupce kroku Vývoj z Kickoffu (ne git user); bez něj placeholder."""
    try:
        owners = json.loads(proj.get("path_owners_json") or "{}")
    except (TypeError, ValueError):
        owners = {}
    owner = owners.get("vyvoj")
    return owner if owner and str(owner).strip().lower() != "ai" else "<jméno>"


def _keyboard_line(proj: dict[str, Any], wt: Path, base_ref: str) -> str:
    """Skutečný autor posledního commitu varianty; bez commitů vývojář z Kickoffu."""
    rc, out, _ = _git(wt, "log", "-1", "--format=%an", f"{base_ref}..HEAD")
    author = out.strip() if rc == 0 else ""
    if author:
        return f"{author} (autor posledního commitu na větvi)"
    return f"{_keyboard_name(proj)} (vývojář z Kickoffu)"


def _tilde(path: str | Path) -> str:
    home = str(Path.home())
    p = str(path)
    return "~" + p[len(home):] if p.startswith(home + "/") else p


def guard_summary(rows: list[dict[str, str]], slug: str) -> str:
    """Guard findings merged into ONE line (counts per check, not one row per variant)."""
    bad = [r for r in rows if r["status"] != "OK"]
    if not bad:
        return "Data leakage guard: bez nálezů."
    counts: dict[str, int] = {}
    for r in bad:
        counts[r["check"]] = counts.get(r["check"], 0) + 1
    worst = "FAIL" if any(r["status"] == "FAIL" for r in bad) else "WARN"
    what = "; ".join(f"{c}× {name}" for name, c in counts.items())
    return (f"Data leakage guard: {worst} — {what}. "
            f"Detail: `pflanzer worktree guard --slug {slug}`")


def render_setup(s: WorktreeSetup) -> str:
    """Compact human view of a setup (no wide tables)."""
    from tool.cli.ux import render
    title, lines, nxt = _setup_view(s)
    return render(title, lines + _setup_warnings(s), nxt, tips_for_project(s.slug, "after_setup"))


VOTE_HINT = ("Vyplň facilitátora, URL a hodnocení; tento klíč `_napoveda` vote ignoruje. "
             "role_preferences: role_idx = číslo role z katalogu 1–18 "
             "(docs/methodology/02-role-catalog.md), NE číslo kroku cesty 1–6. Příklad: "
             "2 = Produkt manažer, 4 = Frontend, 6 = UX / Designer, 7 = Security, 15 = DevOps "
             "(v catalogu je 18 rolí, jedna řádka = jedna role); user_value/effort/risk/"
             "strategic_fit 0 až 1, rationale povinný (jedna věta); commitment_level vyplň "
             "vždy (0 = nezapojím se, 1 = jen připomínky, 2 = pomůžu, 3 = co-creation) — "
             "Go potřebuje, aby se tým za vítěze postavil aspoň ze 60 %. Zápis: "
             "`pflanzer record --spec <tento soubor>`.")


def role_label(idx: int) -> str:
    """Lidský název role z katalogu (1–18); prázdný řetězec, když katalog nejde načíst."""
    try:
        from tool.cli.roles import load_catalog
        for r in load_catalog()["roles"]:
            if int(r["idx"]) == idx:
                return str(r["label"])
    except Exception:  # noqa: BLE001 — jen popisek
        pass
    return ""


def vote_template(slug: str, variants: tuple[str, ...] | list[str],
                  builder: str = DEFAULT_BUILDER) -> dict[str, Any]:
    """Předvyplněná šablona specu pro `pflanzer record` (varianty projektu, prázdné URL)."""
    return {
        "_napoveda": VOTE_HINT,
        "slug": slug,
        "facilitator": "",
        "votes": [{
            "name": v, "builder": builder, "description": "", "prototype_url": "",
            "role_preferences": [{"role_idx": 1, "role": role_label(1), "user_value": 0.5, "effort": 0.5, "risk": 0.5,
                                  "strategic_fit": 0.5, "commitment_level": None, "rationale": ""}],
        } for v in variants],
        "real_urls": {v: "" for v in variants},
        "decider_call": {"shortlist": [], "rationale": "", "veto_register": [],
                         "parking_lot": []},
    }


def write_vote_template(slug: str, mode: str, base: Path | None = None,
                        builder: str | None = None) -> Path | None:
    """Zapíše `.pflanzer/specs/<slug>-vote.json`, pokud ještě neexistuje (nic nepřepisuje).

    Vrací cestu, když soubor vznikl; None, když už byl (nebo nejde zapsat)."""
    path = Path(base or Path.cwd()) / ".pflanzer" / "specs" / f"{slug}-vote.json"
    if path.exists():
        return None
    variants = PARALLEL_VARIANTS if mode == "parallel" else MOB_VARIANTS
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(vote_template(slug, variants, builder or DEFAULT_BUILDER), ensure_ascii=False, indent=2)
                        + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def _setup_view(s: WorktreeSetup) -> tuple[str, list[str], str]:
    lines = []
    for r in s.repos:
        names = ", ".join(r["worktrees"])
        ws = f", workspace {r['workspace']}" if r.get("workspace") else ""
        lines.append(f"{r['role']}{' (primární)' if r['primary'] else ''}: "
                     f"varianty {names} na větvích `pflanzer/{s.slug}-…` (base {r['branch']}{ws})")
    first = s.repos[0]
    first_path = next(iter(first["worktrees"].values()))
    lines.append(f"Složky: `{_tilde(first_path)}` (ostatní varianty vedle ní)")
    if s.copied_inputs:
        lines.append("Do worktrees zkopírováno (v originu zatím nejsou — commitněte a pushněte): "
                     + ", ".join(f"`{c}`" for c in s.copied_inputs))
    hooks = {r["hook"]["status"] for r in s.repos}
    lines.append("Commit trailery (původ AI kódu): "
                 + ("nainstalovány" if hooks <= {"installed", "ok"} else ", ".join(sorted(hooks))))
    lines.extend(s.builder_notes)
    if s.guard:
        lines.append(guard_summary(s.guard, s.slug))
    py = [x for r in s.repos for x in r["install_results"] if x.get("kind") == "python"]
    if py and all(x["status"] in ("ok", "cached") for x in py):
        lines.append(f"Python: `.venv` a závislosti připravené ve {len(py)} složkách.")
        miss = sorted({t for x in py for t in x.get("dev_tools_missing", [])})
        if miss:
            lines.append(f"Dev nástroje ({', '.join(miss)}) nejsou v pyproject — doplňte je, "
                         "ať je má každý.")
        clients = sorted({x["testclient_missing"] for x in py if x.get("testclient_missing")})
        if clients:
            lines.append(
                f"Testovací klient FastAPI/Starlette (`{'`, `'.join(clients)}`) chyběl — "
                "`starlette.testclient` bez něj padá už při importu. Doinstalováno do `.venv`; "
                f"přidejte ho do dev závislostí ({_testclient_hint(clients[0])}), ať ho má každý "
                "a CI.")
    node = [x for r in s.repos for x in r["install_results"]
            if x.get("status") in ("ok", "cached") and x.get("kind") != "python"]
    if node:
        pms = sorted({str(r.get("package_manager") or "npm") for r in s.repos
                      if any(x in node for x in r["install_results"])})
        lines.append(f"{'/'.join(pms)} závislosti nainstalované "
                     + ("v 1 složce" if len(node) == 1 else f"ve {len(node)} složkách") + ".")
    failed = [x for r in s.repos for x in r["install_results"] if x["status"] == "failed"]
    if failed:
        lines.append(f"Instalace závislostí selhala v {len(failed)} složce(ích) — "
                     f"zkuste `{failed[0].get('cmd')}` ručně.")
    if s.builder == "manual":
        nxt = (f"Pište kód ve složkách variant (`cd {_tilde(first_path)}`; ostatní vedle ní), "
               "commitujte a pushněte; pak `pflanzer record --spec .pflanzer/specs/"
               f"{s.slug}-vote.json`")
    elif s.mode == "mob":
        from tool.cli.tier import MOB_ITERATIONS, QUICK_BUILD_MINUTES, project_tier
        quick = project_tier(s.slug) == "quick" and MOB_ITERATIONS["quick"] == 1
        nxt = (f"`cd {_tilde(s.worktrees[0])} && claude` — MOB Build, max 5 lidí u 1 monitoru, "
               "rotace 8 min, "
               + (f"1 kolo × {QUICK_BUILD_MINUTES} min (Quick)" if quick else "pauza po 25 min"))
    else:
        extra = "".join(f" --add-dir {o['worktrees']['A']}" for o in s.repos[1:] if "A" in o["worktrees"])
        nxt = (f"`cd {_tilde(first_path)} && claude{extra}` — varianta A; B a C stejně v sousedních "
               "složkách (každá dvojice u klávesnice pracuje v jedné složce). "
               f"Prompty: `pflanzer prompts --slug {s.slug}`")
    return f"Worktrees připravené — `{s.slug}`", lines, nxt


def _setup_warnings(s: WorktreeSetup) -> list[str]:
    out: list[str] = []
    if s.init_missing:
        miss = "; ".join(f"{m['repo']}: {', '.join(m['missing'])}" for m in s.init_missing)
        # Volitelné (ne problém pro tento Build): CLAUDE.md sekce, aby AI pravidla
        # platila i mimo Pflanzer. Proto info řádek, ne ⚠.
        out.append(f"Volitelně po pilotu: `pflanzer worktree init-pr --slug {s.slug}` přidá do repa "
                   f"CLAUDE.md sekci ({miss}) — AI se pak drží pravidel i mimo Pflanzer.")
    return out


def _setup_json(s: WorktreeSetup) -> dict[str, Any]:
    d = asdict(s)
    d["target_clone_path"] = str(s.target_clone_path)
    d["worktrees"] = [str(w) for w in s.worktrees]
    return d


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main() -> None:
    p = CzechArgumentParser(prog="pflanzer worktree", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    js = {"action": "store_true", "help": "Strojový JSON výstup místo lidského"}

    p_setup = sub.add_parser("setup", help="Naklonuje target repo(y), vytvoří worktrees + hook + guard")
    p_setup.add_argument("--slug", required=True)
    p_setup.add_argument("--mode", choices=["parallel", "mob"], default=None,
                         help="parallel = 3 worktrees A/B/C; mob = 1 worktree, max 5 lidí (ADR-0016). "
                              "Default: projects.session_mode, jinak parallel")
    p_setup.add_argument("--no-install", "--skip-install", dest="no_install", action="store_true",
                         help="Přeskočí install závislostí (rychlejší, ale brány v Ship se přeskočí)")
    p_setup.add_argument("--builder", default=None,
                         help="Čím se kód píše, pro trailer AI-Assisted: manual (bez trailer), "
                              "claude-code, cursor, codex-cli, … Default: z `record`, jinak claude-code")
    p_setup.add_argument("--no-guard", action="store_true", help="Přeskočit data leakage guard")
    p_setup.add_argument("--strict", action="store_true", help="Nenulový exit při nálezu guardu")
    p_setup.add_argument("--json", **js)

    p_guard = sub.add_parser("guard", help="Data leakage guard (secrets, .env*, prod dumpy)")
    p_guard.add_argument("--slug", required=True)
    p_guard.add_argument("--strict", action="store_true", help="Nenulový exit při nálezu")
    p_guard.add_argument("--no-fix", action="store_true", help="Needitovat .gitignore")
    p_guard.add_argument("--json", **js)

    p_init = sub.add_parser("init-pr", help="První PR pilotu: INTEGRATION_GUIDE + CLAUDE.md do target repa")
    p_init.add_argument("--slug", required=True)
    p_init.add_argument("--json", **js)

    p_prev = sub.add_parser("preview", help="Preview per varianta pro non-tech stakeholdery")
    p_prev.add_argument("--slug", required=True)
    p_prev.add_argument("--mode", choices=["draft-pr", "playwright"], default="draft-pr")
    p_prev.add_argument("--run", action="store_true",
                        help="draft-pr: opravdu pushnout + gh pr create (default jen vytiskne příkazy)")
    p_prev.add_argument("--yes", action="store_true",
                        help="draft-pr --run: potvrdit push do remote target repa bez interaktivní otázky")
    p_prev.add_argument("--json", **js)

    p_sess = sub.add_parser("set-session", help="Přepnout trailer Pflanzer-Session (1 = Build, 2 = Rozhodnutí, ship)")
    p_sess.add_argument("--slug", required=True)
    p_sess.add_argument("--session", required=True, choices=list(SESSION_VALUES))
    p_sess.add_argument("--variant", default=None, help="Jen jedna varianta (A/B/C/mob)")
    p_sess.add_argument("--json", **js)

    p_url = sub.add_parser("set-url", help="Uložit preview/PR URL do variants.prototype_url")
    p_url.add_argument("--slug", required=True)
    p_url.add_argument("--variant", required=True)
    p_url.add_argument("--url", required=True)
    p_url.add_argument("--json", **js)

    p_verify = sub.add_parser("verify", help="Verify cwd is in target repo")
    p_verify.add_argument("--slug", required=True)
    p_verify.add_argument("--cwd", default=".")
    p_verify.add_argument("--json", **js)

    args = p.parse_args()

    try:
        _dispatch(args)
    except ValueError as exc:
        die(str(exc))
    except GitAccessError as exc:
        die(exc.human())
    except RuntimeError as exc:
        die(f"Git příkaz selhal: {str(exc)[-300:]}")


def _dispatch(args: argparse.Namespace) -> None:
    if args.cmd == "setup":
        s = setup(args.slug, install_deps=not args.no_install, mode=args.mode,
                  builder=args.builder,
                  run_guard=not args.no_guard)
        title, lines, nxt = _setup_view(s)
        tpl = write_vote_template(args.slug, s.mode, builder=s.builder or None)
        if tpl:
            lines.append(f"Šablona zápisu Buildu: `{tpl}` (vyplníš po Buildu, `pflanzer record --spec`; "
                         "necommituje se).")
        emit(_setup_json(s), title=title, lines=lines + _setup_warnings(s), next_step=nxt,
             tips=[] if args.json else tips_for_project(args.slug, "after_setup"),
             as_json=args.json)
        if args.strict and any(g["status"] != "OK" for g in s.guard):
            sys.exit(2)
    elif args.cmd == "guard":
        rows = guard(args.slug, fix_gitignore=not args.no_fix)
        bad = [r for r in rows if r["status"] != "OK"]
        lines = [f"{r['repo']}/{r['variant']}: {r['check']} — {r['detail']}" for r in bad[:6]]
        if len(bad) > 6:
            lines.append(f"… a dalších {len(bad) - 6} nálezů (`--json` pro všechny)")
        emit(rows, title=f"Data leakage guard — `{args.slug}`",
             lines=lines or ["Bez nálezů — ve všech worktrees je čisto."],
             next_step=(f"opravte nálezy a spusťte `pflanzer worktree guard --slug {args.slug}` znovu"
                        if bad else f"`pflanzer worktree setup --slug {args.slug}` / pokračuj Buildem"),
             tips=[], as_json=args.json)
        if args.strict and bad:
            sys.exit(2)
    elif args.cmd == "init-pr":
        res = init_pr(args.slug)
        lines = []
        for r in res:
            if r["status"] == "nothing-to-do":
                lines.append(f"{r['repo']}: AI-readiness soubory už v base jsou — nic k inicializaci.")
            else:
                lines.append(f"{r['repo']}: {r['status']} ({', '.join(r['changed']) or 'bez změn'}) "
                             f"na `{r['branch']}`")
        cmds = [c for r in res if r["status"] != "nothing-to-do" for c in r.get("commands", [])]
        emit(res, title=f"První PR pilotu — `{args.slug}`", lines=lines,
             next_step=(f"`{cmds[0]}`" if cmds else f"`pflanzer worktree setup --slug {args.slug}`"),
             tips=[], as_json=args.json)
    elif args.cmd == "preview":
        if args.mode == "draft-pr":
            if args.run and not confirm_preview_push(args.slug, assume_yes=args.yes):
                print(f"{BRAND_LINE}\n\n✖ preview --run zrušen: nic nebylo pushnuto. "
                      "Bez interaktivního terminálu potvrď flagem `--yes`.", file=sys.stderr)
                sys.exit(2)
            res = preview_draft_pr(args.slug, run=args.run)
        else:
            res = preview_playwright(args.slug)
        data = {"brand": BRAND_LINE, "slug": args.slug, "mode": args.mode, "results": res}
        lines = []
        for r in res:
            who = r.get("variant", "?")
            extra = r.get("pr_url") or r.get("report") or "; ".join(r.get("missing", [])) or ""
            lines.append(f"Varianta {who}: {r.get('status', '?')}" + (f" — {extra}" if extra else ""))
            if args.mode == "draft-pr" and not args.run:
                lines += [f"  $ {c}" for c in r.get("commands", [])]
            lines += [f"  ! {w}" for w in r.get("warnings", [])]
        hint = next((r["how_to_store"] for r in res if r.get("how_to_store")), None)
        nxt = (hint or (f"`pflanzer worktree preview --slug {args.slug} --run`"
                        if args.mode == "draft-pr" and not args.run
                        else f"pošlete zástupcům odkazy a spusťte `/pm feedback {args.slug}`"))
        emit(data, title=f"Preview — `{args.slug}`", lines=lines or ["Žádné worktrees k náhledu."],
             next_step=nxt,
             tips=[] if args.json else tips_for_project(args.slug, "async", limit=2),
             as_json=args.json)
    elif args.cmd == "set-session":
        res = set_session(args.slug, args.session, args.variant)
        emit(res, title="Session v trailerech přepnutá",
             lines=[f"Varianta {r['variant']}: {r['status']}" for r in res],
             next_step=f"`pflanzer status --slug {args.slug}`", tips=[], as_json=args.json)
    elif args.cmd == "set-url":
        ok = set_prototype_url(args.slug, args.variant, args.url)
        data = {"ok": ok, "message": "uloženo" if ok else
                f"varianta {args.variant} v DB neexistuje — nejdřív voting (quick_session.py vote)"}
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        elif ok:
            emit(data, title=f"Preview URL varianty {args.variant} uložena",
                 lines=[args.url], next_step=f"`/pm feedback {args.slug}`", tips=[])
        else:
            die(data["message"])
        sys.exit(0 if ok else 1)
    else:
        ok, msg = verify_cwd_in_target(args.slug, Path(args.cwd).resolve())
        if args.json:
            print(json.dumps({"ok": ok, "message": msg}))
        else:
            emit({"ok": ok, "message": msg},
                 title="Jsi v target repu" if ok else "Jsi v jiném repu",
                 lines=[msg], next_step=(_verify_next_step(args.slug) if ok else
                                         f"`cd` do target repa (`pflanzer worktree setup --slug {args.slug}`)"),
                 tips=[])
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
