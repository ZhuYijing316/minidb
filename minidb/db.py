"""Database facade tying together storage, indexes, WAL, transactions and SQL."""
import os
import threading

from .storage import DiskManager, BufferPool
from .btree import BPlusTree
from .wal import WAL
from .types import encode_record, decode_record
from .sql import parse
from .executor import execute, QueryResult


class Table:
    """A table: ordered columns, a primary key, pages of rows and indexes."""

    def __init__(self, name, columns, primary_key=None, root_page=0):
        self.name = name
        self.columns = dict(columns)          # column -> type
        self.primary_key = primary_key
        self.root_page = root_page
        self.indexes = {}                     # column -> BPlusTree
        self._pk_index = {}                   # pk value -> row id (for uniqueness)
        self._next_rid = 0
        if primary_key:
            self.indexes[primary_key] = BPlusTree()
            self.indexes[primary_key + "__unique"] = None  # marker

    def to_meta(self):
        return {
            "name": self.name,
            "columns": list(self.columns.items()),
            "primary_key": self.primary_key,
            "root_page": self.root_page,
            "next_rid": self._next_rid,
        }

    @classmethod
    def from_meta(cls, meta):
        t = cls(meta["name"], meta["columns"], meta["primary_key"], meta["root_page"])
        t._next_rid = meta.get("next_rid", 0)
        return t

    # ---- row I/O --------------------------------------------------------
    def scan(self, buffer):
        for _, row in self.scan_with_ids(buffer):
            yield row

    def scan_with_ids(self, buffer):
        pid = self.root_page
        rid = 0
        seen = set()
        while pid and pid not in seen:
            seen.add(pid)
            page = buffer.get_page(pid)
            for row in page.records(list(self.columns.keys())):
                yield rid, row
                rid += 1
            pid = page.next_page

    def fetch(self, buffer, target_rid):
        for rid, row in self.scan_with_ids(buffer):
            if rid == target_rid:
                return row
        return None

    def page_for_rid(self, buffer, target_rid):
        pid = self.root_page
        rid = 0
        while pid:
            page = buffer.get_page(pid)
            for _ in range(page.count):
                if rid == target_rid:
                    return page
                rid += 1
            pid = page.next_page
        return None


class Transaction:
    """A WAL-backed transaction with an undo log for explicit rollback."""

    def __init__(self, db):
        self.db = db
        self.txid = db._next_txid()
        self.undo = []
        self.state = "active"
        db.wal.begin(self.txid)

    def record_undo(self, table, rid, before):
        self.undo.append((table, rid, before))

    def commit(self):
        if self.state != "active":
            raise RuntimeError(f"cannot commit a {self.state} transaction")
        self.db.wal.commit(self.txid)
        self.state = "committed"
        self.db.flush()

    def rollback(self):
        if self.state != "active":
            raise RuntimeError(f"cannot roll back a {self.state} transaction")
        # Undo in reverse order using recorded before-images.
        for table_name, rid, before in reversed(self.undo):
            if before is None:
                self.db._physical_delete(table_name, rid)
            else:
                self.db._physical_replace(table_name, rid, before)
        # Rebuild indexes from the restored rows — index entries are not
        # part of the page image, so they must be reconstructed.
        self.db._rebuild_indexes()
        self.db.wal.rollback(self.txid)
        self.state = "rolledback"
        self.db.flush()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            if self.state == "active":
                self.rollback()
        elif self.state == "active":
            self.commit()
        return False


class Database:
    """A small SQL database with durable page storage and ACID transactions."""

    MAGIC = "MINIDB1"

    def __init__(self, path, page_capacity=128, wal_path=None, recover=True):
        self.path = path
        wal_path = wal_path or path + ".wal"
        meta_path = path + ".meta"
        self.disk = DiskManager(path)
        self.buffer = BufferPool(self.disk, capacity=page_capacity)
        self.wal = WAL(wal_path)
        self.tables = {}
        self._txid = 0
        self._lock = threading.RLock()
        self._implicit_tx = None
        self._active_tx = None   # explicit transaction, if one is open
        self._read_meta(meta_path)
        if recover:
            self._recover()

    # ---- metadata -------------------------------------------------------
    def _meta_path(self):
        return self.path + ".meta"

    def _read_meta(self, meta_path):
        if not os.path.exists(meta_path):
            return
        import json
        with open(meta_path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        for tmeta in meta.get("tables", []):
            self.tables[tmeta["name"]] = Table.from_meta(tmeta)

    def _write_meta(self):
        import json
        meta = {"tables": [t.to_meta() for t in self.tables.values()]}
        with open(self._meta_path(), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False)

    # ---- tx ids ---------------------------------------------------------
    def _next_txid(self):
        self._txid += 1
        return self._txid

    # ---- DDL ------------------------------------------------------------
    def create_table(self, name, columns, primary_key=None):
        if name in self.tables:
            raise ValueError(f"table {name} already exists")
        root = self.disk.allocate_page()
        page = self.buffer.get_page(root)
        page.dirty = True
        table = Table(name, columns, primary_key, root)
        self.tables[name] = table
        self._write_meta()
        return table

    def create_index(self, table_name, column):
        table = self.table(table_name)
        if column not in table.columns:
            raise ValueError(f"no such column {column}")
        if column in table.indexes:
            return
        tree = BPlusTree()
        for rid, row in table.scan_with_ids(self.buffer):
            tree.insert(row.get(column), rid)
        table.indexes[column] = tree
        self._write_meta()

    def table(self, name):
        try:
            return self.tables[name]
        except KeyError:
            raise ValueError(f"no such table: {name}")

    # ---- row mutation ---------------------------------------------------
    def _insert_row(self, table_name, record):
        table = self.table(table_name)
        if table.primary_key:
            pk = record.get(table.primary_key)
            idx = table.indexes[table.primary_key]
            if idx.search(pk):
                raise ValueError(f"duplicate primary key {pk!r}")
        rid = table._next_rid
        page = self._append_to_table(table, record)
        table._next_rid += 1
        for col, tree in list(table.indexes.items()):
            if tree is not None:
                tree.insert(record.get(col), rid)
        # WAL + undo (before=None marks an inserted row) in the active tx.
        tx = self._implicit()
        tx.record_undo(table_name, rid, None)
        tx.db.wal.write(tx.txid, "INSERT", table_name, after=record, key=rid)
        return rid

    def _append_to_table(self, table, record):
        pid = table.root_page
        page = None
        seen = set()
        while pid and pid not in seen:
            seen.add(pid)
            p = self.buffer.get_page(pid)
            if p.append(record, list(table.columns.keys())):
                page = p
                break
            if p.next_page == 0:
                new_pid = self.disk.allocate_page()
                p.next_page = new_pid
                page = self.buffer.get_page(new_pid)
                page.append(record, list(table.columns.keys()))
                break
            pid = p.next_page
        if page is None:
            raise RuntimeError("failed to append row")
        page.dirty = True
        return page

    def _update_row(self, table_name, rid, before, after):
        table = self.table(table_name)
        self._physical_replace(table_name, rid, after)
        tx = self._implicit()
        tx.record_undo(table_name, rid, before)
        tx.db.wal.write(tx.txid, "UPDATE", table_name, before=before, after=after, key=rid)
        for col, tree in list(table.indexes.items()):
            if tree is not None:
                tree.delete(before.get(col), rid)
                tree.insert(after.get(col), rid)

    def _delete_row(self, table_name, rid, row):
        self._physical_delete(table_name, rid)
        table = self.table(table_name)
        for col, tree in list(table.indexes.items()):
            if tree is not None:
                tree.delete(row.get(col), rid)
        tx = self._implicit()
        tx.record_undo(table_name, rid, row)
        tx.db.wal.write(tx.txid, "DELETE", table_name, before=row, key=rid)

    def _physical_replace(self, table_name, rid, after):
        # Locate the page containing rid and rewrite it wholesale.
        table = self.table(table_name)
        all_rows = list(table.scan_with_ids(self.buffer))
        pid = table.root_page
        seen = set()
        while pid and pid not in seen:
            seen.add(pid)
            page = self.buffer.get_page(pid)
            # Rebuild this page's records from the authoritative list.
            page.buf[16:] = b"\x00" * (len(page.buf) - 16)
            import struct
            struct.pack_into("<II", page.buf, 8, 0, 16)
            page.dirty = True
            pid = page.next_page
        # Rewrite all rows in order across pages
        table._next_rid = 0
        for _, row in all_rows:
            if _ == rid:
                row = after
            self._append_to_table_without_wal(table, row)

    def _append_to_table_without_wal(self, table, record):
        rid = table._next_rid
        self._append_to_table(table, record)
        table._next_rid += 1
        return rid

    def _physical_delete(self, table_name, rid):
        table = self.table(table_name)
        # scan_with_ids yields (rid, row) tuples — keep the row dicts only.
        rows = [row for _, row in table.scan_with_ids(self.buffer)]
        rows = [row for i, row in enumerate(rows) if i != rid]
        self._rewrite_table(table, rows)

    def _rewrite_table(self, table, rows):
        pid = table.root_page
        seen = set()
        pages = []
        while pid and pid not in seen:
            seen.add(pid)
            pages.append(self.buffer.get_page(pid))
            pid = page.next_page if (page := pages[-1]) else 0
        for page in pages:
            page.buf[16:] = b"\x00" * (len(page.buf) - 16)
            import struct
            struct.pack_into("<II", page.buf, 8, 0, 16)
            page.next_page = 0
            page.dirty = True
        table._next_rid = 0
        for row in rows:
            self._append_to_table_without_wal(table, row)

    # ---- transaction helpers -------------------------------------------
    def _implicit(self):
        """Return the transaction that should receive undo/WAL records.

        When an explicit ``with db.transaction()`` block is open, its undo
        log is used so a single rollback undoes all statements in the block.
        Otherwise an autocommit transaction is used.
        """
        if self._active_tx is not None and self._active_tx.state == "active":
            return self._active_tx
        if self._implicit_tx is None or self._implicit_tx.state != "active":
            self._implicit_tx = Transaction(self)
        return self._implicit_tx

    def transaction(self):
        if self._active_tx is not None and self._active_tx.state == "active":
            raise RuntimeError("nested transactions are not supported")
        self._active_tx = Transaction(self)
        return self._active_tx

    def commit(self):
        tx = self._active_tx if (self._active_tx and self._active_tx.state == "active") \
            else self._implicit_tx
        if tx and tx.state == "active":
            tx.commit()
            self.flush()
        if self._active_tx and self._active_tx.state != "active":
            self._active_tx = None

    def rollback(self):
        tx = self._active_tx if (self._active_tx and self._active_tx.state == "active") \
            else self._implicit_tx
        if tx and tx.state == "active":
            tx.rollback()
            self.flush()
        if self._active_tx and self._active_tx.state != "active":
            self._active_tx = None

    def flush(self):
        self.buffer.flush_all()
        self._write_meta()

    def _rebuild_indexes(self):
        for table in self.tables.values():
            for col in list(table.indexes):
                table.indexes[col] = BPlusTree()
            for rid, row in table.scan_with_ids(self.buffer):
                for col, tree in table.indexes.items():
                    if tree is not None:
                        tree.insert(row.get(col), rid)

    # ---- SQL ------------------------------------------------------------
    def execute(self, sql):
        with self._lock:
            node = parse(sql)
            result = execute(self, node)
            write_stmt = not isinstance(node, list) and node.__class__.__name__ in (
                "Insert", "Update", "Delete", "CreateTable", "CreateIndex")
            # Inside an explicit transaction, statements join it; do not
            # autocommit each one. Otherwise autocommit immediately.
            if write_stmt and not (self._active_tx and self._active_tx.state == "active"):
                self.commit()
            return result

    # ---- recovery -------------------------------------------------------
    def _recover(self):
        """Replay committed transactions from the WAL onto current pages."""
        def apply(txid, entry):
            table_name = entry["table"]
            if table_name not in self.tables:
                return
            op = entry["op"]
            if op == "INSERT":
                record = entry["after"]
                self._append_to_table_without_wal(self.tables[table_name], record)
        # Only replay if the data file is empty (fresh recovery). For an
        # already-populated database we rely on committed flushes.
        if self.disk.num_pages == 0:
            self.wal.replay(apply)
            self.buffer.flush_all()
            self._write_meta()

    # ---- introspection --------------------------------------------------
    def stats(self):
        return {
            "tables": list(self.tables.keys()),
            "pages": self.disk.num_pages,
            "wal_entries": len(self.wal),
            "buffered_pages": len(self.buffer.cache),
        }

    def explain(self, sql):
        node = parse(sql)
        if hasattr(node, "__class__") and node.__class__.__name__ == "Select":
            pred = None
            from .executor import _match_index_predicate
            pred = _match_index_predicate(node.where)
            if pred and pred[0] in self.table(node.table).indexes:
                return f"INDEX SCAN on {node.table}.{pred[0]}"
            return f"TABLE SCAN on {node.table}"
        return "STATEMENT"

    def close(self):
        self.buffer.close()
        self.wal.close()
        self._write_meta()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
