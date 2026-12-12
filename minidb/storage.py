"""Fixed-size page storage with an LRU buffer pool."""
import json
import os
import struct
from collections import OrderedDict

PAGE_SIZE = 4096
HEADER_FMT = "<IIII"  # page_id, next_page, record_count, used_bytes
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 16


class Page:
    """A 4 KiB page. Header + a sequence of length-prefixed JSON records."""

    def __init__(self, pid, buf=None):
        self.pid = pid
        self.buf = bytearray(buf) if buf is not None else bytearray(PAGE_SIZE)
        if buf is None:
            struct.pack_into(HEADER_FMT, self.buf, 0, pid, 0, 0, HEADER_SIZE)
        self.dirty = False

    @property
    def next_page(self):
        return struct.unpack_from(HEADER_FMT, self.buf, 4)[0]

    @next_page.setter
    def next_page(self, value):
        struct.pack_into("<I", self.buf, 4, value)
        self.dirty = True

    @property
    def count(self):
        return struct.unpack_from(HEADER_FMT, self.buf, 8)[0]

    @property
    def used(self):
        return struct.unpack_from(HEADER_FMT, self.buf, 12)[0]

    def append(self, record, columns):
        payload = json.dumps([record.get(c) for c in columns],
                             ensure_ascii=False).encode("utf-8")
        need = 4 + len(payload)
        if self.used + need > PAGE_SIZE:
            return False
        struct.pack_into("<I", self.buf, self.used, len(payload))
        self.buf[self.used + 4:self.used + 4 + len(payload)] = payload
        struct.pack_into("<II", self.buf, 8, self.count + 1, self.used + need)
        self.dirty = True
        return True

    def records(self, columns):
        pos = HEADER_SIZE
        for _ in range(self.count):
            n = struct.unpack_from("<I", self.buf, pos)[0]
            payload = bytes(self.buf[pos + 4:pos + 4 + n])
            yield dict(zip(columns, json.loads(payload.decode("utf-8"))))
            pos += 4 + n

    def __repr__(self):
        return f"<Page {self.pid} count={self.count} used={self.used}>"


class DiskManager:
    """Reads/writes fixed-size pages to a single data file."""

    def __init__(self, path):
        self.path = path
        mode = "r+b" if os.path.exists(path) else "w+b"
        self.fh = open(path, mode)
        self.num_pages = os.path.getsize(path) // PAGE_SIZE
        # Reserve page 0 as a superblock placeholder so that 0 can be used
        # as the "no next page" sentinel and real pages start at 1.
        if self.num_pages == 0:
            self.fh.write(bytes(Page(0).buf))
            self.fh.flush()
            self.num_pages = 1
        self.closed = False

    def read_page(self, pid):
        self._check()
        self.fh.seek(pid * PAGE_SIZE)
        raw = self.fh.read(PAGE_SIZE)
        if len(raw) < PAGE_SIZE:
            raw += b"\x00" * (PAGE_SIZE - len(raw))
        return Page(pid, raw)

    def write_page(self, page):
        self._check()
        self.fh.seek(page.pid * PAGE_SIZE)
        self.fh.write(bytes(page.buf))
        self.fh.flush()
        page.dirty = False

    def allocate_page(self):
        self._check()
        pid = self.num_pages
        self.num_pages += 1
        # Write a properly initialised page header (pid, next=0, count=0,
        # used=HEADER_SIZE). Writing raw zeros would leave used=0 and the
        # first record would overwrite the header itself.
        page = Page(pid)
        self.fh.seek(pid * PAGE_SIZE)
        self.fh.write(bytes(page.buf))
        self.fh.flush()
        return pid

    def _check(self):
        if self.closed:
            raise RuntimeError("disk manager is closed")

    def close(self):
        if not self.closed:
            self.fh.close()
            self.closed = True


class BufferPool:
    """LRU page cache with dirty tracking."""

    def __init__(self, disk, capacity=128):
        self.disk = disk
        self.capacity = capacity
        self.cache = OrderedDict()

    def get_page(self, pid):
        if pid in self.cache:
            page = self.cache.pop(pid)
            self.cache[pid] = page
            return page
        page = self.disk.read_page(pid)
        self._evict_if_needed()
        self.cache[pid] = page
        return page

    def _evict_if_needed(self):
        while len(self.cache) >= self.capacity:
            _, page = self.cache.popitem(last=False)
            if page.dirty:
                self.disk.write_page(page)

    def flush_all(self):
        for page in self.cache.values():
            if page.dirty:
                self.disk.write_page(page)

    def close(self):
        self.flush_all()
        self.disk.close()
