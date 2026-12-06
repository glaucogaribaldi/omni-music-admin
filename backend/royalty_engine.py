"""Allocation of the EUR fixture at line-level settlement precision."""
from calendar import monthrange
from datetime import date
from decimal import Decimal
from fractions import Fraction


class Pending(ValueError):
    """The original line is retained for review."""


def select_rule(conn, catalog, recording, domain, period):
    year, month = map(int, period.split("-"))
    start = date(year, month, 1).isoformat()
    end = date(year, month, monthrange(year, month)[1]).isoformat()
    # With monthly reports, a mid-month rule change needs finer usage dates.
    for scope in (recording, ""):
        rows = conn.execute("""
            SELECT regola_id, tipo_regola, beneficiario_test, quota_percento, dal
            FROM split_rules WHERE catalogo_id=? AND dominio=?
            AND COALESCE(registrazione_id,'')=? AND dal<=?
            ORDER BY dal DESC, beneficiario_test
        """, (catalog, domain, scope, end)).fetchall()
        if not rows:
            continue
        latest = rows[0][4]
        if latest > start:
            raise Pending("Regola variata nel mese: verificare la competenza")
        applicable = [row for row in rows if row[4] == latest]
        if len({r[0] for r in applicable}) != 1:
            raise Pending("Regole concorrenti")
        return applicable
    raise Pending("Nessuna regola applicabile")


def allocate_eur(net, rows):
    """Largest remainder, stable beneficiary tie break, including reversals."""
    cents = Fraction(Decimal(str(net))) * 100
    if cents.denominator != 1:
        raise Pending("Importo con precisione superiore al centesimo")
    weights = {row[2]: Fraction(str(row[3])) for row in rows}
    if len(weights) != len(rows) or min(weights.values(), default=-1) < 0 or sum(weights.values()) != 100:
        raise Pending("Quote duplicate, negative o con totale diverso da 100")
    raw = {name: abs(cents) * weight / 100 for name, weight in weights.items()}
    parts = {name: int(x) for name, x in raw.items()}
    remainder = int(abs(cents)) - sum(parts.values())
    for name in sorted(parts, key=lambda n: (-(raw[n] - parts[n]), n))[:remainder]:
        parts[name] += 1
    return {name: Decimal(value if cents >= 0 else -value) / 100 for name, value in parts.items()}


def post_master_line(cur, row, import_id, catalog_clients, supplier="DSP Aggregator Demo"):
    line, catalog, isrc, period, currency = row[:5]
    net = Decimal(str(row[5]))
    exp_a, exp_b = row[6:8] if len(row) >= 8 else (None, None)
    client = catalog_clients[catalog]
    code = isrc.strip().upper().replace("-", "")
    matches = cur.execute(
        "SELECT registrazione_id FROM recordings WHERE catalogo_id=? AND isrc_normalized=?",
        (catalog, code)).fetchall()
    rec = matches[0][0] if len(matches) == 1 else None
    rule, label, status, reason = None, "In sospeso", "Sospesa", ""
    parts, rows = {}, []
    try:
        if rec is None:
            raise Pending("ISRC assente o ambiguo nel catalogo")
        if currency != "EUR":
            raise Pending("Valuta da configurare")
        rows = select_rule(cur, catalog, rec, "Master DSP", period)
        parts = allocate_eur(net, rows)
        rule, label = rows[0][:2]
        status = "Riconciliata"
    except Pending as exc:
        reason = str(exc)
    cur.execute("""INSERT INTO royalty_lines
        (riga_id,import_id,catalogo_id,cliente_id,registrazione_id,isrc_test,periodo,valuta,
         netto_ripartibile,regola_applicata_id,tipo_regola_applicata,atteso_A,atteso_B,
         calcolato_A,calcolato_B,stato,motivo_sospensione,fornitore)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (line, import_id, catalog, client, rec, code, period, currency, str(net), rule, label,
         exp_a, exp_b, str(parts.get("Beneficiario A", 0)),
         str(parts.get("Beneficiario B", 0)), status, reason, supplier))
    if status == "Riconciliata":
        cur.executemany("""INSERT INTO royalty_allocations
            (riga_id,catalogo_id,cliente_id,registrazione_id,isrc_test,periodo,
             beneficiario,regola_id,tipo_regola,quota_percento,importo_spettante,valuta)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(line, catalog, client, rec, code, period, name, rule, label, quota,
              str(parts[name]), currency) for _, _, name, quota, _ in rows])
