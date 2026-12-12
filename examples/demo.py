"""End-to-end demo of minidb — run with: python examples/demo.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidb import Database

DB_PATH = os.path.join(tempfile.gettempdir(), "minidb_demo.db")
for suffix in ("", ".meta", ".wal"):
    if os.path.exists(DB_PATH + suffix):
        os.remove(DB_PATH + suffix)

db = Database(DB_PATH)

print("=== DDL ===")
db.execute("CREATE TABLE students (id INT PRIMARY KEY, name TEXT, score FLOAT)")
print("table created")

print("\n=== INSERT ===")
for row in [(1, "Alice", 92.5), (2, "Bob", 78.0),
            (3, "Carol", 88.5), (4, "Dave", 95.0)]:
    db.execute(f"INSERT INTO students VALUES ({row[0]}, '{row[1]}', {row[2]})")
print("4 rows inserted")

print("\n=== SELECT + WHERE + ORDER + LIMIT ===")
res = db.execute("SELECT name, score FROM students WHERE score >= 88 ORDER BY score DESC LIMIT 3")
for r in res.rows:
    print(f"  {r['name']}: {r['score']}")

print("\n=== AGGREGATE ===")
res = db.execute("SELECT COUNT AS n, AVG(score) AS avg_score, MAX(score) AS best FROM students")
print(" ", res.rows[0])

print("\n=== INDEX + EXPLAIN ===")
db.execute("CREATE INDEX ON students(score)")
print(" ", db.explain("SELECT * FROM students WHERE score = 92.5"))
res = db.execute("SELECT name FROM students WHERE score = 92.5")
print("  indexed lookup ->", res.rows[0]["name"])

print("\n=== UPDATE ===")
db.execute("UPDATE students SET score = 100 WHERE id = 2")
print(" ", db.execute("SELECT score FROM students WHERE id = 2").rows[0])

print("\n=== TRANSACTION ROLLBACK ===")
with db.transaction() as tx:
    db.execute("INSERT INTO students VALUES (5, 'Eve', 70.0)")
    tx.rollback()
print("  row count after rollback:", len(db.execute("SELECT * FROM students")))

print("\n=== DELETE ===")
db.execute("DELETE FROM students WHERE id = 4")
print("  row count after delete:", len(db.execute("SELECT * FROM students")))

print("\n=== STATS ===")
print(" ", db.stats())

db.close()
print("\nDone. Files:", [f for f in os.listdir(tempfile.gettempdir()) if f.startswith("minidb_demo")])
