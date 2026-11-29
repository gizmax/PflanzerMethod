Pflanzer Method | pflanzer.cz/method

# Role card #18 — Solution / Domain architect

> Za 20 minut nad diffem potvrdíš, že varianty nesahají do cizích domén a nerozbijí jiný tým.

**Krok cesty:** Vývoj (architektura) · **Kde jsi:** okno — Async okno nad PR diffem

Status v catalogu: **volitelná (trigger)** · Kdy se zve: Multi-team scope (≥ 3 týmy) nebo komplexní doména (vyžaduje Event Storming) nebo regulovaný SDLC?

## Přines do svého okna
- Hranice domén, kterých se varianty dotýkají
- Seznam týmů, které změna ovlivní
- Svou část firemního standardu (`.pflanzer/STANDARD.md`): Kód a frameworky (architektonické zásady); stačí odkaz nebo „nemáme“
- Pro hlubší kontrolu (stupeň Full): bounded contexts a domain model, integration map, ADR archiv, breaking-change registr

## Podepisuješ
- Breaking-change registr
- Domain delta a dependency map per bounded context
- ADR drafty

## Kdy jsi u toho
- Quick (60–90 min) — **nepřítomna**: multi-team scope se v Quick nedělá
- Lean (3 h) — **async**: review breaking changes v Async okně
- Full (5–6 h) — **celý běh**: při > 3 týmech federovaný model

## Hlasuješ o
Skóruješ všechny 4 dimenze; risk za tebe = dopad na ostatní bounded contexts.

Preference matrix: `user_value` · `effort` · `risk` · `strategic_fit`; tvoje váha: **risk**, **strategic_fit**. K tomu commitment level 0–3 pro Async okno.

## Okamžitě hlas
- Varianta sahá do bounded contextu jiného týmu bez jeho vědomí
- Víc než 3 týmy ve scope bez federovaného modelu
- Breaking change bez záznamu v registru

## AI proxy
**Režim 2 — Konzultativní (AI proxy + human sign-off 24-48 h).** Může tě nahradit AI? **Není to krok cesty** (ADR-0023); AI pomůže u typických vzorů, doménový úsudek je tvůj. Sub-agent: `.claude/agents/solution-architect-expert.md`.

---

Detail: `docs/methodology/02-role-catalog.md` § 18 · stupně: `docs/methodology/00-lean-pflanzer.md` § Tři stupně jedné metody
