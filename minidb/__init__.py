"""minidb — a small relational database kernel written from scratch in Python.

Layers (bottom to top):
    types.py     value types, coercion, comparison, record codec
    storage.py   fixed-size pages + LRU buffer pool + disk manager
    btree.py     B+ tree index with ordered and range scans
    wal.py       write-ahead log for ACID transactions & crash recovery
    sql.py       SQL tokenizer + recursive-descent parser -> AST
    executor.py  filter / project / aggregate / sort / index scans
    db.py        Database facade tying it all together

    from minidb import Database
    db = Database("app.db")
    db.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)")
    db.execute("INSERT INTO users VALUES (1, 'Alice', 30)")
    result = db.execute("SELECT name, age FROM users WHERE age > 25")
    print(result.as_list())
    db.close()
"""
from .types import INT, TEXT, FLOAT, BOOL, DataError, normalize_type, coerce, compare
from .storage import Page, DiskManager, BufferPool, PAGE_SIZE
from .btree import BPlusTree, BPlusNode
from .wal import WAL
from .sql import tokenize, parse, SQLSyntaxError
from .executor import QueryResult, execute
from .db import Database, Table, Transaction

__all__ = [
    "INT", "TEXT", "FLOAT", "BOOL", "DataError", "normalize_type", "coerce", "compare",
    "Page", "DiskManager", "BufferPool", "PAGE_SIZE",
    "BPlusTree", "BPlusNode", "WAL",
    "tokenize", "parse", "SQLSyntaxError",
    "QueryResult", "execute", "Database", "Table", "Transaction",
]
__version__ = "0.1.0"
