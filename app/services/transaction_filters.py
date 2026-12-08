"""Shared salary scheme filters for transaction history and manual exports."""

MONTHLY_CYCLE_SQL = """CASE
    WHEN UPPER(TRIM(COALESCE(p.siklus_gaji,'A'))) IN ('A','B','C','D')
    THEN UPPER(TRIM(COALESCE(p.siklus_gaji,'A'))) ELSE 'A' END"""

WEEKLY_CUTOFF_SQL = """(
    SELECT c.cutoff_hari FROM clients c
    WHERE c.name_key = LOWER(TRIM(p.perusahaan_induk))
      AND c.cutoff_mingguan_aktif=1 LIMIT 1
)"""

WEEKDAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")


def cycle_filter_options(db, scope, params):
    """Offer only effective schemes used by employees visible to this admin."""
    rows = db.execute(f"""SELECT DISTINCT {MONTHLY_CYCLE_SQL} AS siklus,
        {WEEKLY_CUTOFF_SQL} AS cutoff_hari FROM pegawai p WHERE {scope}""", params).fetchall()
    used = {f"W{int(row['cutoff_hari'])}" if row["cutoff_hari"] is not None else row["siklus"]
            for row in rows}
    options = [(cycle, f"Siklus {cycle} (mulai tanggal {day})")
               for cycle, day in (("A", 1), ("B", 16), ("C", 21), ("D", 26))]
    options.extend((f"W{day}", f"Cutoff {label} (mingguan)") for day, label in enumerate(WEEKDAYS))
    return [(value, label) for value, label in options if value in used]


def normalize_cycle_filter(value):
    value = (value or "ALL").strip().upper()
    return value if value in ("A", "B", "C", "D", *(f"W{day}" for day in range(7))) else "ALL"


def cycle_filter_sql(value):
    """Filter the effective scheme; weekly employees do not also match monthly."""
    cycle = normalize_cycle_filter(value)
    if cycle.startswith("W"):
        return f" AND {WEEKLY_CUTOFF_SQL} = ?", [int(cycle[1:])]
    if cycle != "ALL":
        return f" AND {WEEKLY_CUTOFF_SQL} IS NULL AND {MONTHLY_CYCLE_SQL} = ?", [cycle]
    return "", []


def transaction_cycle_label(row):
    if row["cutoff_hari"] is not None:
        return f"Cutoff {WEEKDAYS[int(row['cutoff_hari'])]} (mingguan)"
    return row["siklus"]
