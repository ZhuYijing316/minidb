"""Write-ahead log for crash recovery and atomic transactions.

Each line is a JSON record describing an operation within a transaction:
BEGIN, INSERT / UPDATE / DELETE (with before & after row images), COMMIT or
ROLLBACK. On recovery, only transactions with a COMMIT record are replayed;
incomplete ones are discarded — this is the essence of WAL-based atomicity.
"""
import json
import os


class WAL:
    def __init__(self, path):
        self.path = path
        self._fh = open(path, "a+", encoding="utf-8")
        self._fh.seek(0)
        self.entries = []
        for line in self._fh:
            line = line.strip()
            if line:
                try:
                    self.entries.append(json.loads(line))
                except json.JSONDecodeError:
                    # Ignore a torn last record (simulated crash mid-write).
                    continue

    def log(self, entry):
        self._fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._fh.flush()
        self.entries.append(entry)

    def begin(self, txid):
        self.log({"op": "BEGIN", "txid": txid})

    def write(self, txid, op, table, before=None, after=None, key=None):
        self.log({"op": op, "txid": txid, "table": table,
                  "before": before, "after": after, "key": key})

    def commit(self, txid):
        self.log({"op": "COMMIT", "txid": txid})

    def rollback(self, txid):
        self.log({"op": "ROLLBACK", "txid": txid})

    def committed_txids(self):
        return {e["txid"] for e in self.entries if e["op"] == "COMMIT"}

    def replay(self, apply_fn):
        """Replay committed transactions through ``apply_fn(txid, entry)``.

        ``apply_fn`` is called for every logged write belonging to a
        transaction that has a COMMIT record, in original order.
        """
        committed = self.committed_txids()
        for entry in self.entries:
            if entry["op"] in ("INSERT", "UPDATE", "DELETE") and entry["txid"] in committed:
                apply_fn(entry["txid"], entry)

    def stats(self):
        counts = {}
        for e in self.entries:
            counts[e["op"]] = counts.get(e["op"], 0) + 1
        return counts

    def close(self):
        self._fh.close()

    def __len__(self):
        return len(self.entries)
