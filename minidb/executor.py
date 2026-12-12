"""Query executor: filters, projections, aggregates, ordering and index scans."""
from . import sql as S
from .types import compare, coerce


class QueryResult:
    def __init__(self, columns, rows, message=None):
        self.columns = columns
        self.rows = rows          # list of dicts
        self.message = message

    def __repr__(self):
        if self.message:
            return f"<QueryResult {self.message}>"
        return f"<QueryResult columns={self.columns} rows={len(self.rows)}>"

    def as_list(self):
        return [[r.get(c) for c in self.columns] for r in self.rows]

    def first(self):
        return self.rows[0] if self.rows else None

    def __len__(self):
        return len(self.rows)


def eval_expr(expr, row):
    """Evaluate an expression AST node against a row dictionary."""
    if isinstance(expr, S.Literal):
        return expr.value
    if isinstance(expr, S.Column):
        return row.get(expr.name)
    if isinstance(expr, S.UnaryOp):
        v = eval_expr(expr.operand, row)
        if expr.op == "NOT":
            return not _truthy(v)
        if expr.op == "-":
            return -v
        if expr.op == "+":
            return v
        raise ValueError(f"unknown unary op {expr.op}")
    if isinstance(expr, S.BinaryOp):
        op = expr.op
        if op == "AND":
            return _truthy(eval_expr(expr.left, row)) and _truthy(eval_expr(expr.right, row))
        if op == "OR":
            return _truthy(eval_expr(expr.left, row)) or _truthy(eval_expr(expr.right, row))
        a = eval_expr(expr.left, row)
        b = eval_expr(expr.right, row)
        if op == "=": return compare(a, b) == 0
        if op == "!=": return compare(a, b) != 0
        if op == "<": return compare(a, b) < 0
        if op == ">": return compare(a, b) > 0
        if op == "<=": return compare(a, b) <= 0
        if op == ">=": return compare(a, b) >= 0
        if op == "+": return a + b
        if op == "-": return a - b
        if op == "*": return a * b
        if op == "/": return a / b
        if op == "%": return a % b
        raise ValueError(f"unknown op {op}")
    raise ValueError(f"unknown expression {expr!r}")


def _truthy(v):
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)) and v == 0:
        return False
    return True


def _match_index_predicate(where):
    """If WHERE is a simple ``col = literal`` return (col, value), else None."""
    if isinstance(where, S.BinaryOp) and where.op == "=":
        if isinstance(where.left, S.Column) and isinstance(where.right, S.Literal):
            return where.left.name, where.right.value
        if isinstance(where.right, S.Column) and isinstance(where.left, S.Literal):
            return where.right.name, where.left.value
    return None


def execute_select(db, node: S.Select):
    table = db.table(node.table)
    # Choose plan: index scan if the predicate hits an indexed column.
    predicate = _match_index_predicate(node.where)
    used_index = None
    if predicate and predicate[0] in table.indexes:
        col, val = predicate
        used_index = (col, val)
        candidates = []
        for rid in table.indexes[col].search(val):
            rec = table.fetch(db.buffer, rid)
            if rec is not None:
                candidates.append(rec)
        rows = candidates
    else:
        rows = list(table.scan(db.buffer))

    if node.where is not None:
        rows = [r for r in rows if _truthy(eval_expr(node.where, r))]

    # Aggregation
    if isinstance(node.fields, list) and any(isinstance(f, S.Aggregate) for f in node.fields):
        return _aggregate(node, rows)

    # Projection
    if node.fields == "*":
        columns = list(table.columns.keys())
        projected = [dict(r) for r in rows]
    else:
        columns = []
        for f in node.fields:
            if isinstance(f, S.Column):
                columns.append(f.name)
            else:
                columns.append(str(f))
        projected = []
        for r in rows:
            out = {}
            for f in node.fields:
                name = f.name if isinstance(f, S.Column) else str(f)
                out[name] = eval_expr(f, r)
            projected.append(out)

    # Ordering
    if node.order_by:
        field, desc = node.order_by
        projected.sort(key=lambda r: (r.get(field) is None, r.get(field)),
                       reverse=desc)

    # Limit
    if node.limit is not None:
        projected = projected[:node.limit]

    return QueryResult(columns, projected)


def _aggregate(node, rows):
    columns, values = [], []
    for f in node.fields:
        if isinstance(f, S.Aggregate):
            name = f.alias or f"{f.func}({f.expr.name if isinstance(f.expr, S.Column) else '*'})"
            columns.append(name)
            vals = []
            for r in rows:
                v = eval_expr(f.expr, r) if not (f.func == "COUNT" and isinstance(f.expr, S.Column) and f.expr.name == "*") else 1
                if v is not None:
                    vals.append(v)
            if f.func == "COUNT":
                values.append(len(vals))
            elif f.func == "SUM":
                values.append(sum(vals) if vals else None)
            elif f.func == "AVG":
                values.append(sum(vals) / len(vals) if vals else None)
            elif f.func == "MIN":
                values.append(min(vals) if vals else None)
            elif f.func == "MAX":
                values.append(max(vals) if vals else None)
        else:
            columns.append(str(f))
            values.append(None)
    # All aggregates describe one result row, not one row per aggregate.
    return QueryResult(columns, [{c: v for c, v in zip(columns, values)}])


def execute(db, node):
    """Dispatch a parsed statement. Returns a QueryResult."""
    if isinstance(node, list):
        return [execute(db, n) for n in node]
    if isinstance(node, S.Explain):
        inner = execute(db, node.statement)
        inner.message = f"EXPLAIN: {node.statement.__class__.__name__}"
        return inner
    if isinstance(node, S.Select):
        return execute_select(db, node)

    if isinstance(node, S.CreateTable):
        db.create_table(node.name, node.columns, node.primary_key)
        return QueryResult([], [], f"Table {node.name} created")

    if isinstance(node, S.CreateIndex):
        db.create_index(node.table, node.column)
        return QueryResult([], [], f"Index on {node.table}.{node.column} created")

    if isinstance(node, S.Insert):
        table = db.table(node.table)
        cols = node.columns or list(table.columns.keys())
        if len(cols) != len(node.values):
            raise ValueError("column/value count mismatch")
        record = {}
        for col, vnode in zip(cols, node.values):
            typ = table.columns[col]
            record[col] = coerce(vnode.value, typ)
        rid = db._insert_row(node.table, record)
        return QueryResult([], [], f"1 row inserted (rid={rid})")

    if isinstance(node, S.Update):
        table = db.table(node.table)
        all_rows = list(table.scan_with_ids(db.buffer))
        changed = []
        for rid, row in all_rows:
            if node.where and not _truthy(eval_expr(node.where, row)):
                continue
            newrow = dict(row)
            for col, expr in node.assignments:
                newrow[col] = coerce(eval_expr(expr, row), table.columns[col])
            changed.append((rid, row, newrow))
        if changed:
            replacements = {rid: new for rid, _, new in changed}
            ordered = [replacements.get(rid, row) for rid, row in all_rows]
            db._rewrite_table(table, ordered)
            tx = db._implicit()
            for rid, before, after in changed:
                tx.record_undo(node.table, rid, before)
                db.wal.write(tx.txid, "UPDATE", node.table,
                             before=before, after=after, key=rid)
            db._rebuild_indexes()
        return QueryResult([], [], f"{len(changed)} rows updated")

    if isinstance(node, S.Delete):
        table = db.table(node.table)
        all_rows = list(table.scan_with_ids(db.buffer))
        doomed = []
        for rid, row in all_rows:
            if node.where is None or _truthy(eval_expr(node.where, row)):
                doomed.append((rid, row))
        if doomed:
            doomed_rids = {rid for rid, _ in doomed}
            kept = [row for rid, row in all_rows if rid not in doomed_rids]
            db._rewrite_table(table, kept)
            tx = db._implicit()
            for rid, row in doomed:
                tx.record_undo(node.table, rid, row)
                db.wal.write(tx.txid, "DELETE", node.table, before=row, key=rid)
            db._rebuild_indexes()
        return QueryResult([], [], f"{len(doomed)} rows deleted")

    raise ValueError(f"cannot execute {node!r}")
