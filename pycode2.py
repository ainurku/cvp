import sys
import oracledb
from collections import defaultdict

from formula_run import run_formula, extract_identifiers

# ------------------------------------------------
# Helpers
# ------------------------------------------------
def q(name: str) -> str:
    """Quoted identifier for Oracle"""
    return ".".join(f'"{p}"' for p in name.split("."))


def parse_column_mapping(mapping_str: str):
    """
    '"A":A "B":B "C":C'
    -> {'A': 'A', 'B': 'B', 'C': 'C'}
    """
    return dict(p.split(":") for p in mapping_str.replace('"', '').split())


def topo_sort(graph: dict):
    """Dependency graph için topological sort"""
    graph = {k: set(v) for k, v in graph.items()}
    order = []

    while graph:
        ready = [k for k, v in graph.items() if not v]
        if not ready:
            raise ValueError("Cyclic dependency detected")

        for r in ready:
            order.append(r)
            del graph[r]
            for deps in graph.values():
                deps.discard(r)

    return order


def normalize_row(row: dict):
    """numeric string values to int/float"""
    for k, v in row.items():
        if isinstance(v, str):
            try:
                row[k] = float(v) if "." in v else int(v)
            except ValueError:
                pass
    return row


# ------------------------------------------------
# KPI LOADER
# ------------------------------------------------
def load_kpi_from_db(conn, kpi_id):
    cur = conn.cursor()

    # KPI ana tablo
    cur.execute("""
        SELECT table_name
        FROM kpi_indicator
        WHERE id = :1
    """, [kpi_id])

    row = cur.fetchone()
    if not row:
        raise ValueError(f"KPI not found: {kpi_id}")

    table_name = row[0]
    id_column = "ID"  # varsayım

    # KPI formüller
    cur.execute("""
        SELECT column_name, expression_string
        FROM kpi_indicator_indicator_map
        WHERE main_indicator_id = :1
          AND expression_string IS NOT NULL
        ORDER BY order_number
    """, [kpi_id])

    # formulas = {col: expr for col, expr in cur.fetchall()}
    # return table_name, id_column, formulas
    formulas = {}
    mapping = {}

    for col, expr in cur.fetchall():
        formulas[col] = expr
        mapping[col] = col  # output column

        # 👇 insert input columns where used in formula
        for ident in extract_identifiers(expr):
            mapping.setdefault(ident, ident)

    return table_name, id_column, formulas, mapping

# ------------------------------------------------
# MAIN
# ------------------------------------------------
def main():
    # if len(sys.argv) < 3:
    #     print(
    #         "Usage:\n"
    #         "python pythoncode.py <KPI_ID> "
    #         '\'"A":A "B":B "C":C "X_MIN":X_MIN "X_MAX":X_MAX\''
    #     )
    #     sys.exit(1)
    # kpi_id = int(sys.argv[1])
    # mapping = parse_column_mapping(sys.argv[2])

    if len(sys.argv) != 2:
        print("Usage: python pycode2.py <KPI_ID>")
        sys.exit(1)

    kpi_id = int(sys.argv[1])


    # ------------------------------------------------
    # DB connect
    # ------------------------------------------------
    conn = oracledb.connect(
        user="MATH_USER",
        password="Mypswd123$",
        host="172.169.88.80",
        port=1521,
        sid="DEV"
    )

    # ------------------------------------------------
    # KPI load
    # ------------------------------------------------
    # table, id_column, formulas = load_kpi_from_db(conn, kpi_id)
    table, id_column, formulas, mapping = load_kpi_from_db(conn, kpi_id)



    print("TABLE:", table)
    print("FORMULAS:", formulas)

    # ------------------------------------------------
    # Dependency graph
    # ------------------------------------------------
    graph = {}
    for target, expr in formulas.items():
        deps = extract_identifiers(expr)
        graph[target] = {d for d in deps if d in formulas}

    order = topo_sort(graph)
    print("Execution order:", order)

    # ------------------------------------------------
    # Required input columns
    # ------------------------------------------------
    required = set()
    for expr in formulas.values():
        required |= extract_identifiers(expr)
    required -= set(formulas.keys())

    # ------------------------------------------------
    # SELECT
    # ------------------------------------------------
    select_cols = [f"{q(id_column)} AS ID_KEY"]
    for c in sorted(required):
        if c not in mapping:
            raise ValueError(f"Missing mapping for input column '{c}'")
        select_cols.append(f"{q(mapping[c])} AS {c}")

    select_sql = f"""
        SELECT {", ".join(select_cols)}
        FROM {q(table)}
    """

    print("==== SELECT SQL ====")
    print(select_sql)

    cur = conn.cursor()
    cur.execute(select_sql)
    colnames = [d[0] for d in cur.description]

    update_batches = defaultdict(list)

    # ------------------------------------------------
    # ROW LOOP
    # ------------------------------------------------
    for db_row in cur:
        row = normalize_row(dict(zip(colnames, db_row)))
        row_id = row.pop("ID_KEY")

        values = {}

        for target in order:
            val = run_formula(formulas[target], row)
            row[target] = val
            values[target] = val

        if values:
            key = tuple(sorted(values.keys()))
            update_batches[key].append((values, row_id))

    # ------------------------------------------------
    # UPDATE
    # ------------------------------------------------
    total = 0
    for cols, batch in update_batches.items():
        set_clause = ", ".join(
            f"{q(mapping[c])} = :{i+1}"
            for i, c in enumerate(cols)
        )

        update_sql = f"""
            UPDATE {q(table)}
            SET {set_clause}
            WHERE {q(id_column)} = :{len(cols) + 1}
        """

        params = [
            [*(vals[c] for c in cols), row_id]
            for vals, row_id in batch
        ]

        cur.executemany(update_sql, params)
        total += len(params)

    conn.commit()
    print("UPDATED ROWS:", total)


if __name__ == "__main__":
    main()
