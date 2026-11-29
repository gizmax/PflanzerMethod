---
description: Ship (/pm ship) — quality gates jen na vítěze, skóre ze 100 (práh pilot 80 / production 85; throwaway: skóre informativně, Ship neblokuje), checkpoint provozu, PR do target repa.
---

# Ship (`/pm ship`) — 1–2 dny

> **Cesty:** soubory `docs/…` a `tool/…` zmíněné níže leží v kořeni metody
> (`pflanzer root`), ne v target repu. Tool spouštěj vždy přes `pflanzer <cmd>`.

**Pflanzer Method | pflanzer.cz/method** — brand line vždy na prvním řádku výstupu.

> **Argumenty:** `<slug>` = **první slovo** z `$ARGUMENTS` (zbytek je kontext od uživatele —
> rozhodnutí, jména, poznámky). Bez slugu: `pflanzer status`. Do příkazů dosazuj jen `<slug>`.
> **Zápisy dělá výhradně tool** (`pflanzer …`) — decision log, checkpointy ani DB nikdy needituj ručně.


Ship není session, je to práce vývojářů s automatickými branami + 20min
checkpoint provozu. Předpoklad: Rozhodnutí skončilo **Go** s vítězem.
Krok Provoz musí mít jméno; jinak se zeptej, kdo deploy převezme.
(`/pflanzer-session-3` a `tool/cli/session_3.py` jsou jen technické názvy
tohoto kroku.)

Kód vítěze je ve **worktree target repa** (větev `pflanzer/<slug>-<X>`,
ADR-0009). **Cestu nehledej ručně** (datová složka se liší podle
`PFLANZER_DATA`) — rovnou spusť `pflanzer ship --slug <slug>`: tool
worktree vítěze najde sám, a když chybí, řekne to i s příkazem. Ship gate nic
nekopíruje a na GitHub URL se neptá.
URL buildru (Bolt / v0 / Lovable) je jen fallback u `--prefer-hosted`
projektů (`--repo-urls`); skeleton pro `pilot` / `production` nikdy.

## Krok 1 — Gates jen na vítěze

Před `pflanzer ship` zapiš známé odchylky vítěze od firemního standardu:
`pflanzer standard deviation add --slug <slug> --part <kod|design|pozadavky|hotovy-pr> --text "…"`.
`SHIP.md` pak uvede oddíl „Firemní standard“; část, která je stále
„nevyplněno“, tam stojí jako otevřené riziko — řekni to uživateli.

```bash
pflanzer ship --slug <slug>
pflanzer ship --slug <slug> --variants A    # výslovně vítěz
```

Jiná varianta než vítěz Rozhodnutí jen s `--rationale "…"` (zapíše se do
decision logu). Ukaž lidský výstup a předej jeho **Doporučení**.

Poražené varianty se nehodnotí ani nehardenují. Tool pustí gates (lint,
typy, testy, security, a11y, build, observability) v branchi vítěze
a vrátí **skóre** jako větu „Skóre X ze 100 z N automatických kontrol“ (částečné, když část kontrol neproběhla; neměří splnění zadání).

Práh: **pilot 80, production 85** (podle risk profilu z Kickoffu).
Security a testy mají dvojnásobnou váhu.

Pod povrchem:

- **Adaptér `pflanzer.gates.yml`** — příkazy gates se berou z adaptéru
  v **base branchi** target repa, ne z branche vítěze (agent ve worktree ho
  mohl „zjednodušit"; report varuje „adapter modified in variant branch —
  ignored"). Bez adaptéru autodetekce stacku; pro Java / .NET / Go
  `pflanzer init gates-template --path <repo>`
  (`tool/templates/README-gates.md`).
- **Minimum gates pro verdikt** — „připraveno" jen když běžely aspoň 4 gates
  včetně `build` a `tests`; jinak `blocked_by: gates:insufficient (…)`.
  Neoverriduje se: bez buildu a testů není co podepsat.
- **Triage hard gate** (`pilot` / `production`, vždy u stupně Full) —
  všechny triage tracky musí být `ok`, jinak `production_ready = false`
  a `blocked_by` odkáže na `/pm triage <slug>`. **Lean / Quick plný triage
  nespouští:** tracky se plní podpisy oken (`pflanzer checkpoint`: zadání →
  discovery, bezpečnost → security + legal, provoz → platform), takže Ship
  blokuje jen nepodepsané nebo zablokované okno (a AI draft bez podpisu
  člověka); `/pm triage` je potřeba jen u stupně Full. Throwaway: neblokuje. Override jen Decider přes
  `pflanzer ship --slug <slug> --override-triage --rationale "…"`
  (zápis do decision logu).

## Krok 2 — Vyhodnocení

- Skóre ≥ práh → připraveno; ukaž gates a co je warning. **Throwaway:** skóre je jen
  informativní, Ship neblokuje (práh 80 / 85 platí pro pilot / production).
- Skóre < práh → konkrétní seznam, co dopravit (security/tests = blocker,
  lint/observability = warning). AskUserQuestion Decideru: pilot s malou
  skupinou a paralelní oprava / pauza a znovu `/pm ship` / Ship i přesto
  (override + rationale do decision logu). Neuhýbej: gate fail = pozdější bug.
- Ship pod prahem (jen Decider, skóre < práh; triage ani minimum bran se tím
  neobchází): `pflanzer ship --slug <slug> --override-threshold --rationale "…"`
  → verdikt „pod prahem — Ship na odpovědnost Decidera", draft PR, sekce „Výjimka z prahu" v SHIP.md i PR.
  **Výjimka vždy s termínem opravy:** do rationale napiš, co se doopraví,
  kdo to udělá a do kdy (např. „a11y a testy do 14 dní, Jan“); jinak se z
  výjimky stane trvalý stav.

## Krok 3 — Checkpoint provozu (20 min)

Zástupce kroku Provoz (20 min) potvrdí **checklist**:

- [ ] **Rollback** — jak se vrátíme a za jak dlouho (jedním příkazem / vypnutím flagu)
- [ ] **On-call** — kdo to má první týden na telefonu
- [ ] **První hodina po nasazení** — co se sleduje (chyby, latence, metrika z Kickoffu) a kdo se dívá
- [ ] **Feature flag** — dá se zapnout jen pro malou skupinu a vypnout bez deploye
- [ ] Monitoring, strop nákladů AI a deploy plán

Podepiš (zapíše se i do decision logu v target repu):

```bash
pflanzer checkpoint --slug <slug> provoz --by "<jméno>" --note "<deploy, monitoring, rollback>"
pflanzer checkpoint --slug <slug> --list    # stav všech oken
```

Ship pilotu/production blokuje, dokud nejsou podepsaná všechna okna
(zadání podepisuje Kickoff sám). Pilot bez osobních dat má místo oken
Bezpečnost & právo a Provoz jedno sloučené okno Bezpečnost a provoz
(`checkpoint … bezpecnost-provoz`); s osobními daty jsou okna zvlášť, Právo
(DPIA) samostatně jen u Full, když triage DPIA odložil. AI návrh podpis
člověka nikdy nepřepíše. Plný triage (`/pm triage`) jen regulované;
u Lean ho podpisy oken nahrazují.

Podepisuje-li okno s výhradami, zapiš je jako podmínky — přenesou se do
SHIP.md, těla PR (checklist `- [ ] …`) i `compliance.md`:

```bash
pflanzer checkpoint --slug <slug> bezpecnost --by "<jméno>" --note "OK s podmínkami" \
  --conditions "CSRF; rate limit; informace dle čl. 13"
```

Ship podmínky nehlídá jako bránu (neblokuje), ale v hlavičce SHIP.md ukáže,
kolik jich musí PR splnit.

**Když je krok Provoz zastoupen AI** (`AI:devops-platform-expert`): spusť
sub-agenta **`devops-platform-expert`** nad deploy plánem a checklistem výše
a zapiš návrh:

```bash
pflanzer checkpoint --slug <slug> provoz --ai --agent devops-platform-expert \
  --note "<předkontrola: rollback, on-call, první hodina, flag>"
```

`throwaway` — stačí AI. `pilot` — podepíše vývojář z jádra (`--by`).
`production` — člověk z provozu. Do podpisu Ship blokuje (nebo Decider
vědomě `--override-triage --rationale`). Totéž platí pro čekající draft
bezpečnosti & práva z Buildu.

## Krok 4 — PR a další krok

PR vítěze do `main` target repa přes běžnou pipeline a review; poražené
větve smaž. AI asistenci značí jen trailery (`Pflanzer-Variant`,
`Pflanzer-Session: ship`, `AI-Assisted`) a PR labely `pflanzer`,
`ai-generated`, `pflanzer:<slug>` — autor commitu je vývojář u klávesnice,
nikdy AI (`Co-Authored-By` s AI ne); `/pm handoff` je vygeneruje do SHIP.md
spolu s read-only kontrolou trailerů (AI provenance, N11) a viditelností
AI nákladů (tokeny Claude Code per varianta a za cyklus; USD jen s ceníkem,
`tool/templates/README-ai-usage.md`). **Jeden** další krok:

> Další krok: `/pm handoff <slug>` — balíček per role a metriky pilotu;
> po merge vítěze `/pm retro <slug>` (měření outcome T+7/30/60/90).

## Co NEDĚLAT

- Nehodnoť poražené varianty.
- Nepřebíjej skóre ručně; override jen přes Decidera s rationale.
- Nemerguj bez checkpointu provozu.
- Neupravuj `pflanzer.gates.yml` v branchi vítěze — Ship gate ho ignoruje.
- Neobcházej triage gate ústním „security to ví" — jen `--override-triage`
  s rationale.

## Reference

- `docs/decisions/0021-mala-skupina-cela-cesta.md`
- `docs/methodology/07-handoff-do-vyvoje.md` § AI code provenance
- `docs/decisions/0009-worktree-in-target-repo.md`
- `tool/cli/session_3.py`, `tool/cli/quality_gates.py`, `tool/cli/handoff_pr.py`
