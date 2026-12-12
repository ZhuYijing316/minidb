import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidb import (
    Database, BPlusTree, WAL, tokenize, parse, SQLSyntaxError,
    coerce, INT, TEXT, FLOAT, BOOL, compare,
)


class TypeTests(unittest.TestCase):
    def test_coerce(self):
        self.assertEqual(coerce("42", INT), 42)
        self.assertEqual(coerce("3.5", FLOAT), 3.5)
        self.assertEqual(coerce(True, INT), 1)
        self.assertTrue(coerce("true", BOOL))
        self.assertEqual(coerce(123, TEXT), "123")

    def test_compare_nulls_first(self):
        self.assertLess(compare(None, 5), 0)
        self.assertGreater(compare(5, None), 0)
        self.assertEqual(compare(None, None), 0)


class BPlusTreeTests(unittest.TestCase):
    def test_insert_search(self):
        t = BPlusTree(order=4)
        for i in [5, 3, 8, 1, 2, 7, 9, 4, 6]:
            t.insert(i, i * 10)
        for i in range(1, 10):
            self.assertEqual(t.search(i), [i * 10])
        self.assertEqual(t.search(99), [])
        self.assertEqual(len(t), 9)

    def test_duplicate_keys(self):
        t = BPlusTree(order=4)
        t.insert(5, "a")
        t.insert(5, "b")
        t.insert(5, "c")
        self.assertEqual(t.search(5), ["a", "b", "c"])

    def test_range_scan(self):
        t = BPlusTree(order=4)
        for i in range(20):
            t.insert(i, i)
        got = list(t.range_search(low=3, high=7))
        self.assertEqual([k for k, _ in got], [3, 4, 5, 6, 7])

    def test_ordered_after_many_inserts(self):
        t = BPlusTree(order=5)
        import random
        vals = list(range(100))
        random.shuffle(vals)
        for v in vals:
            t.insert(v, v)
        self.assertEqual(t.keys(), list(range(100)))
        self.assertTrue(t.validate())

    def test_delete(self):
        t = BPlusTree(order=4)
        t.insert(1, "a")
        t.insert(1, "b")
        self.assertTrue(t.delete(1, "a"))
        self.assertEqual(t.search(1), ["b"])
        self.assertTrue(t.delete(1, "b"))
        self.assertEqual(t.search(1), [])


class SQLParserTests(unittest.TestCase):
    def test_tokenize(self):
        toks = tokenize("SELECT name FROM users WHERE age >= 18")
        types = [t.type for t in toks]
        self.assertIn("SELECT", types)
        self.assertIn("WHERE", types)
        self.assertEqual(toks[-1].type, "EOF")

    def test_parse_create(self):
        node = parse("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)")
        self.assertEqual(node.__class__.__name__, "CreateTable")
        self.assertEqual(node.name, "users")
        self.assertEqual(node.primary_key, "id")
        self.assertEqual(len(node.columns), 3)

    def test_parse_insert(self):
        node = parse("INSERT INTO users VALUES (1, 'Alice', 30)")
        self.assertEqual(node.__class__.__name__, "Insert")
        self.assertEqual(node.table, "users")
        self.assertEqual(node.values[1].value, "Alice")

    def test_parse_select(self):
        node = parse("SELECT name, age FROM users WHERE age > 20 ORDER BY age DESC LIMIT 5")
        self.assertEqual(node.__class__.__name__, "Select")
        self.assertEqual(node.limit, 5)
        self.assertEqual(node.order_by, ("age", True))

    def test_parse_arithmetic(self):
        node = parse("SELECT * FROM t WHERE a + b * 2 > 10")
        self.assertEqual(node.__class__.__name__, "Select")

    def test_parse_aggregate(self):
        node = parse("SELECT COUNT AS n FROM users")
        self.assertEqual(node.fields[0].func, "COUNT")
        self.assertEqual(node.fields[0].alias, "n")

    def test_syntax_error(self):
        with self.assertRaises(SQLSyntaxError):
            parse("SELEC * FROM t")


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_create_and_insert(self):
        self.db.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)")
        self.db.execute("INSERT INTO users VALUES (1, 'Alice', 30)")
        self.db.execute("INSERT INTO users VALUES (2, 'Bob', 25)")
        res = self.db.execute("SELECT * FROM users")
        self.assertEqual(len(res), 2)
        self.assertEqual(res.rows[0]["name"], "Alice")

    def test_where_filter(self):
        self.db.execute("CREATE TABLE t (id INT, x INT)")
        for i in range(10):
            self.db.execute(f"INSERT INTO t VALUES ({i}, {i * i})")
        res = self.db.execute("SELECT id FROM t WHERE x > 25")
        self.assertEqual(sorted(r["id"] for r in res.rows), [6, 7, 8, 9])

    def test_primary_key_uniqueness(self):
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, v TEXT)")
        self.db.execute("INSERT INTO t VALUES (1, 'a')")
        with self.assertRaises(ValueError):
            self.db.execute("INSERT INTO t VALUES (1, 'b')")

    def test_update(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        self.db.execute("INSERT INTO t VALUES (1, 10)")
        self.db.execute("INSERT INTO t VALUES (2, 20)")
        self.db.execute("UPDATE t SET v = 99 WHERE id = 1")
        res = self.db.execute("SELECT v FROM t WHERE id = 1")
        self.assertEqual(res.first()["v"], 99)

    def test_delete(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        for i in range(5):
            self.db.execute(f"INSERT INTO t VALUES ({i}, {i})")
        self.db.execute("DELETE FROM t WHERE id > 2")
        res = self.db.execute("SELECT * FROM t")
        self.assertEqual(len(res), 3)

    def test_aggregates(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        for v in [1, 2, 3, 4]:
            self.db.execute(f"INSERT INTO t VALUES (0, {v})")
        res = self.db.execute("SELECT COUNT AS n, SUM(v) AS s, AVG(v) AS a FROM t")
        self.assertEqual(res.first()["n"], 4)
        self.assertEqual(res.first()["s"], 10)
        self.assertEqual(res.first()["a"], 2.5)

    def test_order_limit(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        for v in [5, 1, 4, 2, 3]:
            self.db.execute(f"INSERT INTO t VALUES (0, {v})")
        res = self.db.execute("SELECT v FROM t ORDER BY v ASC LIMIT 3")
        self.assertEqual([r["v"] for r in res.rows], [1, 2, 3])

    def test_index_scan(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        for i in range(20):
            self.db.execute(f"INSERT INTO t VALUES ({i}, {i * 3})")
        self.db.execute("CREATE INDEX ON t(v)")
        plan = self.db.explain("SELECT * FROM t WHERE v = 12")
        self.assertIn("INDEX SCAN", plan)
        res = self.db.execute("SELECT id FROM t WHERE v = 12")
        self.assertEqual(res.first()["id"], 4)

    def test_index_updated_on_write(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        self.db.execute("INSERT INTO t VALUES (1, 10)")
        self.db.execute("CREATE INDEX ON t(v)")
        self.db.execute("UPDATE t SET v = 20 WHERE id = 1")
        res = self.db.execute("SELECT * FROM t WHERE v = 20")
        self.assertEqual(len(res), 1)
        res = self.db.execute("SELECT * FROM t WHERE v = 10")
        self.assertEqual(len(res), 0)

    def test_explicit_transaction_rollback(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        self.db.execute("INSERT INTO t VALUES (1, 10)")
        with self.db.transaction() as tx:
            self.db.execute("INSERT INTO t VALUES (2, 20)")
            tx.rollback()
        res = self.db.execute("SELECT * FROM t")
        self.assertEqual(len(res), 1)

    def test_transaction_commit(self):
        self.db.execute("CREATE TABLE t (id INT, v INT)")
        with self.db.transaction() as tx:
            self.db.execute("INSERT INTO t VALUES (1, 10)")
            tx.commit()
        res = self.db.execute("SELECT * FROM t")
        self.assertEqual(len(res), 1)

    def test_persistence(self):
        path = os.path.join(self.tmp.name, "persist.db")
        db = Database(path)
        try:
            db.execute("CREATE TABLE t (id INT PRIMARY KEY, v TEXT)")
            db.execute("INSERT INTO t VALUES (1, 'hello')")
        finally:
            db.close()

        db2 = Database(path)
        try:
            res = db2.execute("SELECT * FROM t")
            self.assertEqual(res.first()["v"], "hello")
        finally:
            db2.close()

    def test_multiple_pages(self):
        self.db.execute("CREATE TABLE t (id INT, pad TEXT)")
        for i in range(200):
            self.db.execute(f"INSERT INTO t VALUES ({i}, '{'x' * 30}')")
        res = self.db.execute("SELECT * FROM t")
        self.assertEqual(len(res), 200)
        self.assertGreater(self.db.stats()["pages"], 1)

    def test_explain(self):
        self.db.execute("CREATE TABLE t (id INT)")
        self.assertIn("TABLE SCAN", self.db.explain("SELECT * FROM t WHERE id = 1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
