# ADR-0029 — Nasazení po stupních: nejdřív ukázka, potom pilot

**Pflanzer Method | pflanzer.cz/method**

**Status:** Accepted · 2026-11-29 (upřesněno týž den: ukázku dělá malá skupina)
**Související:** ADR-0017 (stupně Quick / Lean / Full), ADR-0021 (malá
skupina, celá cesta), ADR-0023 (AI náhrada chybějící role), ADR-0025 až
0028, [`../research/vibe-coding-ve-firmach-2026.md`](../research/vibe-coding-ve-firmach-2026.md)

## Kontext

Cíl: firma má metodu nasadit snadno a k prvním výsledkům se dostat
kontrolovaně.

Dnešní vstup tomu neodpovídá. [`../zacni.md`](../zacni.md) po firmě hned na
začátku chce zhruba týden přípravy, jména u šesti kroků cesty, okna
v kalendářích a podpisy; první výsledek je vidět po zhruba osmi dnech.
Kratší cesta existuje (stupeň Quick, `/pm live`, podle plánu 60–90 minut),
ale dokumenty ji uvádějí jako poznámku pro ty, kdo spěchají.

ADR-0025 až 0028 navíc přidala kroky (reviewer, věty „proč“, vysvětlení
zpět, základna, nestabilita). Každý z nich má důvod, ale dohromady zvyšují
práh pro tým, který metodu ještě neviděl běžet.

Rešerše o vibe codingu ukazuje, že firmy už vlastní prototypy mají: staví
je lidé z byznysu a produktu a zasekávají se na napojení a nasazení. Tým
tedy často přichází s hotovou skicou, ne s prázdným zadáním.

## Varianty

| Varianta | Pro | Proti |
|----------|-----|-------|
| A. Stav dnes (vstup je pilot) | Nic se nemění; první výsledek je rovnou PR | Vysoký práh; firma platí týden přípravy, než cokoli uvidí |
| **B. Tři stupně nasazení s podmínkou přechodu: ukázka, pilot, další piloty** | První výsledek za jedno odpoledne v malé skupině; každý další závazek až po vlastním důkazu; používá stupně, které nástroj už má | Ukázka není důkaz účinnosti; hrozí, že tým u ukázky zůstane |
| C. Zrušit část pravidel pilotu | Nejjednodušší pilot | Ztrácí kontrolu přesně tam, kde jde kód do produkce |

## Rozhodnutí

Varianta **B**.

1. **Stupeň 1, ukázka.** Odpověď „demo“ v Kickoffu, stupeň Quick,
   `/pm live`. Ukázku dělá **malá skupina se zástupci celé cesty**, ne
   vývojář sám: jádro 3–4 lidé (produkt, design, vývoj), Decider na
   15 minut, bezpečnost & právo a provoz na krátký náhled bez podpisu.
   Skupina je to, co ukázka firmě předvádí. AI náhrada chybějící role
   (ADR-0023) je nouzové řešení, ne výchozí stav. Plán: instalace zhruba
   30 minut, Kickoff a Build 60–90 minut; celá ukázka včetně sběru
   feedbacku a Rozhodnutí je v nástroji plánovaná na 5 člověkodnů.
   Výsledek jsou tři běžící varianty nad reálným repem a Rozhodnutí
   o směru.
2. **Mantinely ukázky.** Varianty žijí v oddělených worktree, pracují jen
   se syntetickými daty, agent nemá přístup do produkce, nic se neslučuje
   a nic se nepodepisuje. Kód ukázky se zahazuje (ADR-0005). Platí
   Constitution target repa.
3. **Přechod na stupeň 2** jen když Decider řekne, že věc stojí za pilot,
   a tým má metriku, kill kritérium a jména šesti kroků. Pilot začíná novým
   Kickoffem.
4. **Stupeň 2, pilot.** Dnešní cesta Lean beze změny: okna, podpisy, brány,
   vítěz jako PR. Před Kickoffem pilotu se uloží základna (ADR-0028).
5. **Stupeň 3, další piloty.** Druhý a třetí pilot na jiné věci. Metoda se
   hodnotí proti základně až tady, ne po prvním pilotu.
6. **Pravidlo pro nová pravidla.** Každé další ADR řekne, od kterého stupně
   platí. Na stupni 1 neplatí žádný krok z ADR-0025 až 0028.
7. **Návrhy z rešerše o vibe codingu** se posuzují stejným měřítkem:
   - prototyp z byznysu je platný vstup do ukázky jako skica k zadání, ne
     jako varianta (podrobnosti vlastním ADR, až se přijme);
   - pravidlo dvou pokusů se doplní jako rada do Buildu, bez nového kroku;
   - bezpečnostní položky se doplní do šablon (Constitution, zadání pro
     agenta), aby platily bez práce týmu; negativní scénář na řízení
     přístupu jen u pilotu s osobními daty;
   - zadání variant vlastními slovy a plán před stavbou se odkládají, dokud
     nebudou data z pilotů; obojí přidává práci do Buildu.

## Důsledky

- `zacni.md` začíná třemi stupni; checklist a okna se vztahují k pilotu.
  `pro-decidera.md` a `00-tldr.md` mají stejné pořadí; web zatím ne.
- `/pm` v repu bez projektu nabízí jako první krok ukázku (`/pm live`);
  tým, který ukázku už má, jde na `/pm start`.
- Časy stupně 1 jsou plán z dokumentace, ne měření. První ukázky je mají
  ověřit; `report summary` čas Buildu zapisuje.
- Ukázka nesmí být vydávána za výsledek metody: neměří dodání do produkce.
  Dokumenty to řeknou výslovně.
- Riziko, že firma zůstane u ukázek: retro eviduje, kolik ukázek přešlo
  v pilot.
