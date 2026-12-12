"""SQL lexer and recursive-descent parser producing a small AST."""
from dataclasses import dataclass, field
from .types import normalize_type


class SQLSyntaxError(ValueError):
    pass


@dataclass
class Token:
    type: str
    value: object
    pos: int

    def __repr__(self):
        return f"Token({self.type}, {self.value!r})"


KEYWORDS = {
    "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "CREATE", "TABLE",
    "PRIMARY", "KEY", "UPDATE", "SET", "DELETE", "AND", "OR", "NOT", "NULL",
    "TRUE", "FALSE", "INT", "INTEGER", "TEXT", "STRING", "VARCHAR", "FLOAT",
    "REAL", "DOUBLE", "BOOL", "BOOLEAN", "COUNT", "SUM", "AVG", "MIN", "MAX",
    "AS", "ORDER", "BY", "LIMIT", "ASC", "DESC", "INDEX", "ON", "EXPLAIN",
}
TYPE_WORDS = {"INT", "INTEGER", "TEXT", "STRING", "VARCHAR", "FLOAT", "REAL",
              "DOUBLE", "BOOL", "BOOLEAN"}
AGG_WORDS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
TWO_CHAR = {"<=", "<=", ">=", ">=", "!=", "<>"}


def tokenize(sql):
    toks = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            j = i
            while j < n and (sql[j].isdigit() or sql[j] == "."):
                j += 1
            raw = sql[i:j]
            value = float(raw) if "." in raw else int(raw)
            toks.append(Token("NUMBER", value, i))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            word = sql[i:j]
            upper = word.upper()
            if upper in KEYWORDS:
                toks.append(Token(upper, upper, i))
            else:
                toks.append(Token("IDENT", word, i))
            i = j
            continue
        if c in "'\"":
            quote = c
            j = i + 1
            buf = []
            while j < n:
                if sql[j] == quote:
                    if j + 1 < n and sql[j + 1] == quote:
                        buf.append(quote)
                        j += 2
                        continue
                    break
                buf.append(sql[j])
                j += 1
            if j >= n:
                raise SQLSyntaxError(f"unterminated string at {i}")
            toks.append(Token("STRING", "".join(buf), i))
            i = j + 1
            continue
        pair = sql[i:i + 2]
        if pair == "<=":
            toks.append(Token("OP", "<=", i)); i += 2; continue
        if pair == ">=":
            toks.append(Token("OP", ">=", i)); i += 2; continue
        if pair in ("!=", "<>"):
            toks.append(Token("OP", "!=", i)); i += 2; continue
        if c in "=<>+-*/%,;().":
            name = {"=": "OP", "<": "OP", ">": "OP", "+": "OP", "-": "OP",
                    "*": "STAR", "/": "OP", "%": "OP", ",": "COMMA",
                    ";": "SEMI", "(": "LPAREN", ")": "RPAREN", ".": "DOT"}[c]
            toks.append(Token(name, c, i))
            i += 1
            continue
        raise SQLSyntaxError(f"unexpected character {c!r} at {i}")
    toks.append(Token("EOF", None, n))
    return toks


# ---- AST nodes ----------------------------------------------------------
@dataclass
class CreateTable:
    name: str
    columns: list            # list of (name, type)
    primary_key: str = None


@dataclass
class Insert:
    table: str
    columns: list            # optional explicit column list
    values: list


@dataclass
class Select:
    table: str
    fields: list             # "*" or list of field expressions
    where: object = None
    order_by: object = None  # (field, desc)
    limit: int = None


@dataclass
class Update:
    table: str
    assignments: list        # list of (column, expr)
    where: object = None


@dataclass
class Delete:
    table: str
    where: object = None


@dataclass
class CreateIndex:
    table: str
    column: str
    name: str = None


@dataclass
class Explain:
    statement: object


@dataclass
class Literal:
    value: object


@dataclass
class Column:
    name: str
    table: str = None


@dataclass
class BinaryOp:
    op: str
    left: object
    right: object


@dataclass
class UnaryOp:
    op: str
    operand: object


@dataclass
class Aggregate:
    func: str
    expr: object
    alias: str = None


class Parser:
    def __init__(self, sql):
        self.tokens = tokenize(sql)
        self.i = 0

    def peek(self):
        return self.tokens[min(self.i, len(self.tokens) - 1)]

    def at(self, *types):
        return self.peek().type in types

    def eat(self, *types):
        t = self.peek()
        if types and t.type not in types:
            raise SQLSyntaxError(f"expected {types}, got {t.type} ({t.value!r}) at {t.pos}")
        self.i += 1
        return t

    def match(self, ttype):
        if self.at(ttype):
            return self.eat(ttype)
        return None

    def parse(self):
        stmts = []
        while not self.at("EOF"):
            stmts.append(self.statement())
            self.match("SEMI")
        if not stmts:
            raise SQLSyntaxError("empty SQL")
        return stmts[0] if len(stmts) == 1 else stmts

    def statement(self):
        if self.match("SELECT"):
            return self.select()
        if self.match("INSERT"):
            return self.insert()
        if self.match("CREATE"):
            if self.match("TABLE"):
                return self.create_table()
            if self.match("INDEX"):
                return self.create_index()
            raise SQLSyntaxError("expected TABLE or INDEX after CREATE")
        if self.match("UPDATE"):
            return self.update()
        if self.match("DELETE"):
            return self.delete()
        if self.match("EXPLAIN"):
            return Explain(self.statement())
        raise SQLSyntaxError(f"unexpected statement token {self.peek().type}")

    # ---- CREATE ---------------------------------------------------------
    def create_table(self):
        name = self.eat("IDENT").value
        self.eat("LPAREN")
        columns = []
        pk = None
        while True:
            col = self.eat("IDENT").value
            typ = normalize_type(self.eat(*TYPE_WORDS).value)
            columns.append((col, typ))
            if self.match("PRIMARY"):
                self.eat("KEY")
                pk = col
            if not self.match("COMMA"):
                break
        self.eat("RPAREN")
        return CreateTable(name, columns, pk)

    def create_index(self):
        name = None
        if not self.at("ON"):
            name = self.eat("IDENT").value
        self.eat("ON")
        table = self.eat("IDENT").value
        self.eat("LPAREN")
        col = self.eat("IDENT").value
        self.eat("RPAREN")
        return CreateIndex(table, col, name)

    # ---- INSERT ---------------------------------------------------------
    def insert(self):
        self.eat("INTO")
        table = self.eat("IDENT").value
        columns = None
        if self.at("LPAREN"):
            self.eat("LPAREN")
            columns = [self.eat("IDENT").value]
            while self.match("COMMA"):
                columns.append(self.eat("IDENT").value)
            self.eat("RPAREN")
        self.eat("VALUES")
        self.eat("LPAREN")
        values = [self.literal()]
        while self.match("COMMA"):
            values.append(self.literal())
        self.eat("RPAREN")
        return Insert(table, columns, values)

    def literal(self):
        t = self.peek()
        if t.type == "NUMBER":
            self.eat("NUMBER"); return Literal(t.value)
        if t.type == "STRING":
            self.eat("STRING"); return Literal(t.value)
        if t.type == "NULL":
            self.eat("NULL"); return Literal(None)
        if t.type == "TRUE":
            self.eat("TRUE"); return Literal(True)
        if t.type == "FALSE":
            self.eat("FALSE"); return Literal(False)
        raise SQLSyntaxError(f"expected literal, got {t.type}")

    # ---- SELECT ---------------------------------------------------------
    def select(self):
        fields = []
        if self.match("STAR"):
            fields = "*"
        else:
            while True:
                fields.append(self.select_expr())
                if not self.match("COMMA"):
                    break
        self.eat("FROM")
        table = self.eat("IDENT").value
        where = self.where_clause()
        order_by = None
        if self.match("ORDER"):
            self.eat("BY")
            field = self.eat("IDENT").value
            desc = False
            if self.match("DESC"):
                desc = True
            else:
                self.match("ASC")
            order_by = (field, desc)
        limit = None
        if self.match("LIMIT"):
            limit = self.eat("NUMBER").value
        return Select(table, fields, where, order_by, limit)

    def select_expr(self):
        if self.peek().type in AGG_WORDS:
            func = self.eat().value
            if self.match("LPAREN"):
                if self.match("STAR"):
                    expr = Column("*")
                else:
                    expr = self.column_ref()
                self.eat("RPAREN")
            else:
                # Bare aggregate (e.g. `COUNT AS n`) implies COUNT(*).
                expr = Column("*")
            alias = None
            if self.match("AS"):
                alias = self.eat("IDENT").value
            return Aggregate(func, expr, alias)
        return self.expression()

    def where_clause(self):
        if self.match("WHERE"):
            return self.expression()
        return None

    # ---- UPDATE / DELETE ------------------------------------------------
    def update(self):
        table = self.eat("IDENT").value
        self.eat("SET")
        assignments = []
        while True:
            col = self.eat("IDENT").value
            self.eat("OP")  # '='
            assignments.append((col, self.expression()))
            if not self.match("COMMA"):
                break
        return Update(table, assignments, self.where_clause())

    def delete(self):
        self.eat("FROM")
        table = self.eat("IDENT").value
        return Delete(table, self.where_clause())

    # ---- expression grammar --------------------------------------------
    def expression(self):
        return self.or_expr()

    def or_expr(self):
        node = self.and_expr()
        while self.match("OR"):
            node = BinaryOp("OR", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.match("AND"):
            node = BinaryOp("AND", node, self.not_expr())
        return node

    def not_expr(self):
        if self.match("NOT"):
            return UnaryOp("NOT", self.not_expr())
        return self.comparison()

    def comparison(self):
        node = self.additive()
        while self.at("OP") and self.peek().value in ("=", "!=", "<", ">", "<=", ">="):
            op = self.eat("OP").value
            node = BinaryOp(op, node, self.additive())
        return node

    def additive(self):
        node = self.multiplicative()
        while self.at("OP") and self.peek().value in ("+", "-"):
            op = self.eat("OP").value
            node = BinaryOp(op, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.unary()
        while self.at("STAR", "OP") and self.peek().value in ("*", "/", "%"):
            op = self.eat().value
            node = BinaryOp(op, node, self.unary())
        return node

    def unary(self):
        if self.at("OP") and self.peek().value in ("+", "-"):
            op = self.eat("OP").value
            return UnaryOp(op, self.unary())
        return self.operand()

    def operand(self):
        if self.at("NUMBER", "STRING", "NULL", "TRUE", "FALSE"):
            return self.literal()
        if self.match("LPAREN"):
            expr = self.expression()
            self.eat("RPAREN")
            return expr
        return self.column_ref()

    def column_ref(self):
        name = self.eat("IDENT").value
        table = None
        if self.match("DOT"):
            table = name
            name = self.eat("IDENT").value
        return Column(name, table)


def parse(sql):
    return Parser(sql).parse()
