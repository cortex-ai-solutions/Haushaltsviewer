"""
04_validate.py – Prüft die extrahierten Daten auf Plausibilität.

Ausführen: python pipeline/04_validate.py

Prüft:
- Vollständigkeit (alle Einzelpläne vorhanden?)
- Summenplausibilität (Personalanteil ~35-45% des Gesamthaushalts)
- Fehlende Beträge (NULL-Quote)
- Haushaltsvolumen gegen Benchmark (Thüringen ~10-12 Mrd. EUR)
"""

import io
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

DB_PATH = Path(__file__).parent.parent / "data" / "haushalt.db"

ERWARTETE_EPS = {"01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "16", "17", "18"}

# Thüringen Haushalt 2024 war ~10,7 Mrd. EUR – 2026 dürfte ähnlich sein
VOLUMEN_MIN = 5_000_000_000   # 5 Mrd. EUR (in TSD EUR: 5.000.000)
VOLUMEN_MAX = 20_000_000_000  # 20 Mrd. EUR


def check(label: str, ok: bool, detail: str = ""):
    status = "✓" if ok else "✗"
    msg = f"  {status} {label}"
    if detail:
        msg += f"  ({detail})"
    print(msg)
    return ok


AUSGABEN_HGR = ("4", "5", "6", "7", "8", "9")
TOLERANZ_EUR = 1.0   # exakter Abgleich, nur Rundung auf ganze Euro

# §1 ThürHhG 2026/2027: Gesamtbetrag des Haushaltsplans (Ausgaben = Einnahmen)
PARAGRAPH1 = {"2026": 14_807_535_300, "2027": 15_135_886_100}

SUMMEN_CSV = Path(__file__).parent.parent / "data" / "summenzeilen_raw.csv"


def abgleich_gesamtplan(cur, is_pilot: bool) -> bool:
    """Einnahmen/Ausgaben 2026/2027 je EP exakt gegen den Gesamtplan."""
    if not cur.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='gesamtplan_referenz'").fetchone()[0]:
        return check("Gesamtplan-Referenz vorhanden", False, "zuerst 02c_parse_gesamtplan.py")
    ref = {r[0]: r[1:] for r in cur.execute(
        "SELECT einzelplan, einnahmen_2026, ausgaben_2026, einnahmen_2027, ausgaben_2027 FROM gesamtplan_referenz")}
    eps = [r[0] for r in cur.execute("SELECT DISTINCT einzelplan FROM haushaltsstellen ORDER BY 1")]
    hgr = ",".join(f"'{h}'" for h in AUSGABEN_HGR)

    print(f"\nAbgleich je Einzelplan gegen den Gesamtplan (Toleranz {TOLERANZ_EUR:.0f} €):")
    print(f"  {'EP':<4} {'Ausgaben 2026':>16} {'Abw. €':>14}  Einn./Ausg. 2026/2027")
    ok_alle = True
    for ep in eps:
        if ep not in ref:
            ok_alle = check(f"EP {ep} im Gesamtplan", False) and ok_alle
            continue
        ist = cur.execute(f"""
            SELECT SUM(CASE WHEN hauptgruppe NOT IN ({hgr}) THEN ansatz_2026 ELSE 0 END),
                   SUM(CASE WHEN hauptgruppe IN ({hgr})     THEN ansatz_2026 ELSE 0 END),
                   SUM(CASE WHEN hauptgruppe NOT IN ({hgr}) THEN ansatz_2027 ELSE 0 END),
                   SUM(CASE WHEN hauptgruppe IN ({hgr})     THEN ansatz_2027 ELSE 0 END)
            FROM haushaltsstellen WHERE einzelplan = ?""", (ep,)).fetchone()
        abw = [(i or 0) - (s or 0) for i, s in zip(ist, ref[ep])]
        ok = all(abs(a) < TOLERANZ_EUR for a in abw)
        print(f"  {'✓' if ok else '✗'} {ep:<4} {(ist[1] or 0):>16,.0f} {abw[1]:>14,.0f}  "
              + " / ".join("ok" if abs(a) < TOLERANZ_EUR else f"{a:+,.0f}" for a in abw))
        ok_alle = ok_alle and ok
    if not is_pilot:
        fehlend = sorted(set(ref) - set(eps))
        if fehlend:
            ok_alle = check("Alle EPs des Gesamtplans geparst", False, f"fehlen: {fehlend}") and ok_alle
    return check("Alle Einzelpläne stimmen exakt mit dem Gesamtplan überein", ok_alle)


def abgleich_paragraph1(cur, is_pilot: bool) -> bool:
    """Summe aller Ausgaben gegen den Gesamtbetrag in §1 ThürHhG."""
    if is_pilot:
        return True
    hgr = ",".join(f"'{h}'" for h in AUSGABEN_HGR)
    ok_alle = True
    for jahr, soll in PARAGRAPH1.items():
        ist = cur.execute(
            f"SELECT SUM(ansatz_{jahr}) FROM haushaltsstellen WHERE hauptgruppe IN ({hgr})").fetchone()[0] or 0
        ok_alle = check(f"Gesamtausgaben {jahr} = §1 ThürHhG", abs(ist - soll) < TOLERANZ_EUR,
                        f"{ist:,.0f} € vs. {soll:,.0f} €") and ok_alle
    return ok_alle


def abgleich_summenzeilen(cur) -> bool:
    """Je Kapitel × Hauptgruppe gegen die Zeile "Summe HGr. N" im Einzelplan.

    Die Summenzeilen enthalten die Titel der Titelgruppen. Nicht jede Gruppe hat
    eine Summenzeile im PDF; diese sind nur über den Gesamtplan-Abgleich je EP
    abgesichert (Anzahl wird ausgewiesen).
    """
    if not SUMMEN_CSV.exists():
        return check("Summenzeilen vorhanden", False, f"{SUMMEN_CSV.name} fehlt, zuerst 02_parse.py")
    import pandas as pd
    soll = pd.read_csv(SUMMEN_CSV, dtype={"einzelplan": str, "kapitel": str, "hauptgruppe": str})
    soll = soll.groupby(["kapitel", "hauptgruppe"])[["ansatz_2026", "ansatz_2027"]].sum()
    ist = pd.DataFrame(cur.execute(
        "SELECT kapitel, hauptgruppe, SUM(ansatz_2026), SUM(ansatz_2027) "
        "FROM haushaltsstellen GROUP BY kapitel, hauptgruppe").fetchall(),
        columns=["kapitel", "hauptgruppe", "ansatz_2026", "ansatz_2027"]
    ).set_index(["kapitel", "hauptgruppe"]).fillna(0)

    vergleich = ist.join(soll, rsuffix="_soll", how="inner").fillna(0)
    abw = vergleich[
        ((vergleich.ansatz_2026 - vergleich.ansatz_2026_soll).abs() >= TOLERANZ_EUR)
        | ((vergleich.ansatz_2027 - vergleich.ansatz_2027_soll).abs() >= TOLERANZ_EUR)
    ]
    # Summenzeilen ohne geparste Titel sind nur ein Fehler, wenn sie Geld enthalten.
    # (z. B. leere Kapitel 0206–0208 mit "Summe HGr. N: 0 0 0" → unerheblich)
    nur_soll = soll.index.difference(ist.index)
    nur_soll = [i for i in nur_soll
                if abs(soll.loc[i, "ansatz_2026"]) >= TOLERANZ_EUR
                or abs(soll.loc[i, "ansatz_2027"]) >= TOLERANZ_EUR]
    print(f"\nAbgleich je Kapitel × Hauptgruppe gegen die Summenzeilen der Einzelpläne:")
    print(f"  {len(vergleich)} von {len(ist)} Gruppen haben eine Summenzeile, "
          f"{len(ist) - len(vergleich)} nur über den Gesamtplan abgesichert")
    for (kap, h), r in abw.head(20).iterrows():
        print(f"  ✗ Kap {kap} HGr {h}: 2026 {r.ansatz_2026:,.0f} vs. {r.ansatz_2026_soll:,.0f} | "
              f"2027 {r.ansatz_2027:,.0f} vs. {r.ansatz_2027_soll:,.0f}")
    for kap, h in nur_soll[:20]:
        print(f"  ✗ Kap {kap} HGr {h}: Summenzeile vorhanden, aber keine Titel geparst")
    return check("Alle Summenzeilen exakt getroffen", abw.empty and len(nur_soll) == 0,
                 f"{len(abw)} Abweichungen, {len(nur_soll)} Gruppen ohne Titel")


def main():
    if not DB_PATH.exists():
        print(f"Datenbank nicht gefunden: {DB_PATH}")
        print("Zuerst ausführen: python pipeline/03_build_db.py")
        raise SystemExit(1)

    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()

    eps_vorhanden = {r[0] for r in cur.execute("SELECT DISTINCT einzelplan FROM haushaltsstellen")}
    is_pilot = len(eps_vorhanden) < 5   # Pilot = weniger als 5 EPs

    print(f"\n=== Validierung: {DB_PATH.name} {'[PILOT-MODUS]' if is_pilot else ''} ===\n")
    alle_ok = True

    # 1. Anzahl Haushaltsstellen
    n = cur.execute("SELECT COUNT(*) FROM haushaltsstellen").fetchone()[0]
    ok = check("Haushaltsstellen vorhanden", n > 0, f"{n} Stellen")
    alle_ok = alle_ok and ok

    # 2. Einzelpläne (im Pilot-Modus nur Info, kein Fehler)
    fehlende = ERWARTETE_EPS - eps_vorhanden
    if is_pilot:
        check(
            f"Einzelplane geladen (Pilot: {len(eps_vorhanden)} EP)",
            True,
            f"Fehlende EPs werden ignoriert im Pilot-Modus"
        )
    else:
        ok = check(
            "Alle 15 Einzelpläne vorhanden" if not fehlende else f"Fehlende EPs: {sorted(fehlende)}",
            len(fehlende) == 0,
            f"{len(eps_vorhanden)} von {len(ERWARTETE_EPS)} EPs",
        )
        alle_ok = alle_ok and ok

    # 3. Ausgabenvolumen 2026 (nur HGr 4-9, ohne Einnahmen HGr 0-3)
    ausgaben_2026 = cur.execute(
        "SELECT SUM(ansatz_2026) FROM haushaltsstellen WHERE hauptgruppe IN ('4','5','6','7','8','9')"
    ).fetchone()[0] or 0
    vol_min = 500_000_000 if is_pilot else VOLUMEN_MIN
    ok = check(
        "Ausgabenvolumen 2026 plausibel (HGr 4-9)",
        vol_min <= ausgaben_2026 <= VOLUMEN_MAX,
        f"{ausgaben_2026 / 1e6:.1f} Mio. EUR",
    )
    alle_ok = alle_ok and ok

    # 4. Personalanteil an Ausgaben (im Pilot-Modus weiter gefasst: 10–85%)
    personal = cur.execute(
        "SELECT SUM(ansatz_2026) FROM haushaltsstellen WHERE hauptgruppe = '4'"
    ).fetchone()[0] or 0
    anteil = personal / ausgaben_2026 * 100 if ausgaben_2026 else 0
    grenze_min, grenze_max = (10, 85) if is_pilot else (15, 55)
    ok = check(
        f"Personalanteil an Ausgaben plausibel ({grenze_min}–{grenze_max} %)",
        grenze_min <= anteil <= grenze_max,
        f"{anteil:.1f} % = {personal / 1e6:.1f} Mio. EUR",
    )
    alle_ok = alle_ok and ok

    # 5. NULL-Quote Ansatz 2026
    null_n = cur.execute(
        "SELECT COUNT(*) FROM haushaltsstellen WHERE ansatz_2026 IS NULL"
    ).fetchone()[0]
    null_pct = null_n / n * 100 if n else 0
    ok = check("NULL-Quote Ansatz 2026 < 10 %", null_pct < 10, f"{null_pct:.1f} % ({null_n} Stellen)")
    alle_ok = alle_ok and ok

    # 6. Top-5 Ministerien nach Volumen
    print("\nTop-5 Ministerien (Ansatz 2026):")
    rows = cur.execute("""
        SELECT ministerium, SUM(ansatz_2026)/1e6 as mio
        FROM haushaltsstellen
        GROUP BY ministerium
        ORDER BY mio DESC
        LIMIT 5
    """).fetchall()
    for ministerium, mio in rows:
        print(f"  {ministerium[:50]:<50}  {mio:>10.1f} Mio. EUR")

    # 7. Hauptgruppen-Übersicht
    print("\nHauptgruppen (Ansatz 2026):")
    rows = cur.execute("""
        SELECT hauptgruppe, hauptgruppe_name, SUM(ansatz_2026)/1e6 as mio
        FROM haushaltsstellen
        GROUP BY hauptgruppe
        ORDER BY hauptgruppe
    """).fetchall()
    for hgr, name, mio in rows:
        print(f"  HGr {hgr} – {name:<40}  {mio:>10.1f} Mio. EUR")

    # 8. Exakter Abgleich gegen amtliche Summen (seit 11.12.2026, vorher ±5 %).
    # Gesamtplan, §1 ThürHhG und die Summenzeilen der Einzelpläne sind
    # unabhängige Angaben desselben Haushalts. Unsere Daten müssen sie auf den
    # Euro treffen, sonst wird nicht veröffentlicht.
    ok = abgleich_gesamtplan(cur, is_pilot)
    alle_ok = alle_ok and ok
    ok = abgleich_paragraph1(cur, is_pilot)
    alle_ok = alle_ok and ok
    ok = abgleich_summenzeilen(cur)
    alle_ok = alle_ok and ok
    con.close()

    print(f"\n{'='*50}")
    if alle_ok:
        print("✓ Alle Prüfungen bestanden – Daten sehen plausibel aus.")
        print("Weiter mit: Dashboard bauen (docs/)")
    else:
        print("✗ Einige Prüfungen fehlgeschlagen.")
        print("Tipp: python pipeline/02_parse.py --debug ep_06  (Struktur prüfen)")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
