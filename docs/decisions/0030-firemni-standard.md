# ADR-0030 — Firemní standard jako vstup před první stavbou

**Pflanzer Method | pflanzer.cz/method**

**Status:** Accepted · 2026-11-29
**Platí od stupně:** ukázka (doporučení), pilot (varování v `doctor`
a zápis v `SHIP.md`)
**Související:** ADR-0009 (worktree v target repu), ADR-0010 (SHIP.md),
ADR-0021 (malá skupina, celá cesta), ADR-0025 (review vítěze), ADR-0029
(nasazení po stupních)

## Kontext

Vítěz jde do produkce jako PR (ADR-0005). Aby ho firma přijala bez
přepisování, musí odpovídat jejímu standardu: jak má vypadat kód, jaké
frameworky a zásady platí, co říká design manuál a jaké jsou požadavky.

Dnes má metoda dva vstupy, oba technické: `docs/INTEGRATION_GUIDE.md`
(stack, konvence, struktura repa) a `.pflanzer/CONSTITUTION.md`
(nepřekročitelná pravidla pro AI). Chybí místo pro:

1. **design** (manuál, knihovna komponent, tokeny, tón textů);
2. **požadavky mimo kód** (přístupnost, výkon, prohlížeče, jazyky);
3. **definici hotového PR** (co musí splnit, aby prošel review).

Tyto věci dnes přicházejí jako připomínky zástupců ve sběru feedbacku
nebo až v review, tedy pozdě. V praxi se osvědčilo dát je do zadání
na začátku.

## Varianty

| Varianta | Pro | Proti |
|----------|-----|-------|
| A. Stav dnes (guide a Constitution) | Žádná práce navíc | Design a požadavky se vymáhají připomínkami na konci |
| B. Rozšířit `INTEGRATION_GUIDE.md` o další oddíly | Jeden soubor | Guide píše vývojář; design a požadavky patří jiným zástupcům a guide by přerostl jednu obrazovku |
| **C. Jeden soubor `.pflanzer/STANDARD.md` se čtyřmi částmi; každou vyplní její zástupce, smí odkázat na existující dokument nebo napsat „nemáme“** | Každý krok cesty dodá svůj standard jednou; firma nic nepřepisuje, jen odkáže; vidět je i to, co chybí | Další soubor v repu; nástroj obsah neověřuje, jen že je vyplněný |
| D. Povinný standard, bez něj Kickoff neprojde | Nejsilnější kontrola | Zvyšuje práh nasazení (proti ADR-0029); firmy bez design manuálu by nezačaly |

## Rozhodnutí

Varianta **C**.

1. **Čtyři části** v `.pflanzer/STANDARD.md`, soubor zakládá
   `pflanzer init`:
   - **Kód a frameworky** (vývoj): odkazuje na `docs/INTEGRATION_GUIDE.md`;
   - **Design** (design): manuál, knihovna komponent, tokeny, tón textů;
   - **Požadavky** (bezpečnost & právo, provoz, produkt): přístupnost,
     výkon, prohlížeče a zařízení, jazyky;
   - **Hotový PR** (vývoj, reviewer): velikost, testy, co kontroluje
     review.
2. **Tři stavy části:** vyplněno (odkaz, cesta v repu nebo text), „nemáme“
   (platná odpověď, firma ji řekne výslovně), nevyplněno.
3. **Vyplňuje zástupce svého kroku**, jednou, před první stavbou. Standard
   se tak dodává na začátku, ne připomínkami na konci.
4. **AI buildeři ho čtou** jako třetí dokument po guide a Constitution.
5. **`pflanzer doctor` varuje**, které části jsou nevyplněné. Kickoff to
   neblokuje.
6. **`SHIP.md` uvádí stav čtyř částí a zapsané odchylky** vítěze od
   standardu (`pflanzer standard deviation add`). Nevyplněná část je
   v `SHIP.md` otevřené riziko.
7. **Po stupních (ADR-0029):** u ukázky je standard doporučení; u pilotu
   platí body 5 a 6.

## Důsledky

- Nástroj neověřuje, že kód standard splňuje; ověřuje jen, že standard
  existuje a že odchylky jsou zapsané. Splnění hlídají brány kvality
  (co jde strojem) a zástupci ve sběru feedbacku a v review.
- Dodržení design manuálu se dál neměří strojově.
- `zacni.md`, `faq.md`, `03-pre-session-priprava.md` a `pro-decidera.md`
  standard uvádějí; web zatím ne.
- Přehodnotit po 3 pilotech: kolik připomínek ve sběru feedbacku se týká
  věcí, které ve standardu byly, a kolik věcí, které v něm chyběly.
