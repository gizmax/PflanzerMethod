Pflanzer Method | pflanzer.cz/method

# Role card #11 — Accessibility expert

> Za 20 minut nad preview potvrdíš, že varianty jdou ovládat klávesnicí, mají čitelný kontrast a popisky formulářů. Nález Kritický / Vysoký blokuje finální rozhodnutí.

**Krok cesty:** Design (přístupnost) · **Kde jsi:** okno — Async a Ship (quickscan nad preview)

Status v catalogu: **doporučená (default-on)** · Kdy se zve: Customer-facing nebo B2B nad 250 zaměstnanců?

## Přines do svého okna
- Rychlou kontrolu přístupnosti každé varianty (8–10 bodů)
- Seznam nálezů se závažností
- Svou část firemního standardu (`.pflanzer/STANDARD.md`): Požadavky (úroveň přístupnosti); stačí odkaz nebo „nemáme“
- Pro hlubší kontrolu (stupeň Full): WCAG 2.2 AA filtr, persona se zdravotním omezením, axe DevTools / Pa11y CI / Lighthouse

## Podepisuješ
- A11y quickscan (8–10 položek) per varianta
- Blocker na „final“ při WCAG Critical / Serious
- Pre-launch human review (screen reader, focus, cognitive load)

## Kdy jsi u toho
- Quick (60–90 min) — **async**: AI udělá axe-core scan, tvůj review v Async okně
- Lean (3 h) — **async**: AI proxy draft + tvůj sign-off v Async okně (24–48 h)
- Full (5–6 h) — **celý běh**: před votingem vedeš A11y quickscan

## Hlasuješ o
Skóruješ všechny 4 dimenze; WCAG Critical / Serious řešíš blockerem, ne nízkým skóre.

Preference matrix: `user_value` · `effort` · `risk` · `strategic_fit`; tvoje váha: **user_value**, **risk**. K tomu commitment level 0–3 pro Async okno.

## Okamžitě hlas
- Varianta nejde ovládat klávesnicí nebo ztrácí focus
- Nízký kontrast nebo chybějící labely formulářů
- Opt-out z role bez podepsané justifikace

## AI proxy
**Režim 2 — Konzultativní (AI proxy + human sign-off 24-48 h).** Může tě nahradit AI? **Částečně** (ADR-0023): automatické kontroly přístupnosti dělá AI jako součást náhrady za Design (podepisuje PdM); kontrola se čtečkou obrazovky před spuštěním je člověk. Sub-agent: `.claude/agents/a11y-expert.md`.

---

Detail: `docs/methodology/02-role-catalog.md` § 11 · stupně: `docs/methodology/00-lean-pflanzer.md` § Tři stupně jedné metody
