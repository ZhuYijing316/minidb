"""An in-memory B+ tree index supporting ordered search and range scans."""
from .types import compare


class BPlusNode:
    def __init__(self, leaf=False):
        self.leaf = leaf
        self.keys = []
        self.children = []   # internal: BPlusNode; leaf: values lists
        self.values = []     # leaf only: list of record ids per key
        self.next = None     # leaf sibling chain

    def __repr__(self):
        kind = "Leaf" if self.leaf else "Internal"
        return f"<BPlus{kind} keys={self.keys}>"


class BPlusTree:
    """B+ tree of order ``order`` (max children per internal node).

    Keys may be any comparable values. Each key maps to a *list* of row ids,
    so non-unique indexes are supported. Insertions keep keys sorted; leaf
    nodes are linked for efficient range scans.
    """

    def __init__(self, order=4):
        if order < 3:
            raise ValueError("order must be >= 3")
        self.order = order
        self.max_keys = order - 1
        self.min_keys = max(1, (order - 1) // 2)
        self.root = BPlusNode(leaf=True)
        self._size = 0

    def __len__(self):
        return self._size

    # ---- search ---------------------------------------------------------
    def _leaf_for(self, key):
        node = self.root
        while not node.leaf:
            idx = 0
            while idx < len(node.keys) and compare(key, node.keys[idx]) >= 0:
                idx += 1
            node = node.children[idx]
        return node

    def search(self, key):
        """Return the list of row ids stored for ``key``."""
        leaf = self._leaf_for(key)
        for i, k in enumerate(leaf.keys):
            c = compare(key, k)
            if c == 0:
                return list(leaf.values[i])
            if c < 0:
                break
        return []

    def range_search(self, low=None, high=None, include_low=True, include_high=True):
        """Yield (key, row_ids) for keys in the given range."""
        leaf = self.root
        while not leaf.leaf:
            leaf = leaf.children[0]
        while leaf is not None:
            for key, ids in zip(leaf.keys, leaf.values):
                if low is not None:
                    c = compare(key, low)
                    if c < 0 or (c == 0 and not include_low):
                        continue
                if high is not None:
                    c = compare(key, high)
                    if c > 0 or (c == 0 and not include_high):
                        return
                yield key, list(ids)
            leaf = leaf.next

    def keys(self):
        return [k for k, _ in self.range_search()]

    # ---- insertion ------------------------------------------------------
    def insert(self, key, row_id):
        leaf = self._leaf_for(key)
        inserted = self._insert_into_leaf(leaf, key, row_id)
        if inserted:
            self._size += 1
        if len(leaf.keys) > self.max_keys:
            self._split(leaf)
        return inserted

    def _insert_into_leaf(self, leaf, key, row_id):
        for i, k in enumerate(leaf.keys):
            c = compare(key, k)
            if c == 0:
                leaf.values[i].append(row_id)
                return False
            if c < 0:
                leaf.keys.insert(i, key)
                leaf.values.insert(i, [row_id])
                return True
        leaf.keys.append(key)
        leaf.values.append([row_id])
        return True

    def _split(self, node):
        mid = len(node.keys) // 2
        up_key = node.keys[mid]
        sibling = BPlusNode(leaf=node.leaf)
        if node.leaf:
            # Leaf split: the promoted key remains in the right leaf as data.
            sibling.keys = node.keys[mid:]
            sibling.values = node.values[mid:]
            sibling.next = node.next
            node.next = sibling
            node.keys = node.keys[:mid]
            node.values = node.values[:mid]
        else:
            # Internal split: the promoted key is NOT kept in either node;
            # it becomes the separator in the parent. Children split at mid+1.
            sibling.keys = node.keys[mid + 1:]
            sibling.children = node.children[mid + 1:]
            node.keys = node.keys[:mid]
            node.children = node.children[:mid + 1]

        if node is self.root:
            new_root = BPlusNode(leaf=False)
            new_root.keys = [up_key]
            new_root.children = [node, sibling]
            self.root = new_root
            return
        parent = self._find_parent(self.root, node)
        idx = parent.children.index(node)
        parent.keys.insert(idx, up_key)
        parent.children.insert(idx + 1, sibling)
        if len(parent.keys) > self.max_keys:
            self._split(parent)

    def _find_parent(self, node, child):
        """Return the parent of ``child``, or None if not found."""
        if node.leaf:
            return None
        for c in node.children:
            if c is child:
                return node
            found = self._find_parent(c, child)
            if found is not None:
                return found
        return None

    # ---- deletion (remove one row id for a key) -------------------------
    def delete(self, key, row_id=None):
        leaf = self._leaf_for(key)
        for i, k in enumerate(leaf.keys):
            if compare(key, k) == 0:
                if row_id is None:
                    leaf.values.pop(i)
                    leaf.keys.pop(i)
                    self._size -= 1
                    return True
                if row_id in leaf.values[i]:
                    leaf.values[i].remove(row_id)
                    if not leaf.values[i]:
                        leaf.values.pop(i)
                        leaf.keys.pop(i)
                        self._size -= 1
                    return True
        return False

    # ---- validation -----------------------------------------------------
    def validate(self):
        """Check ordering and leaf-chain consistency. Returns True if valid."""
        leaves = []

        def collect(node):
            if node.leaf:
                leaves.append(node)
                return True
            if len(node.children) != len(node.keys) + 1:
                return False
            for child in node.children:  # left-to-right (in-order)
                if not collect(child):
                    return False
            return True

        if not collect(self.root):
            return False
        for node in leaves:
            if any(compare(a, b) > 0 for a, b in zip(node.keys, node.keys[1:])):
                return False
        for a, b in zip(leaves, leaves[1:]):
            if a.next is not b:
                return False
            if a.keys and b.keys and compare(a.keys[-1], b.keys[0]) >= 0:
                return False
        return True

    def __repr__(self):
        return f"<BPlusTree order={self.order} size={self._size} height={self._height()}>"

    def _height(self):
        h, node = 0, self.root
        while not node.leaf:
            h += 1
            node = node.children[0]
        return h + 1
