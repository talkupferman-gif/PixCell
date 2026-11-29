"""Byte-bounded cache for immutable prediction fragments within one operation."""

from collections import OrderedDict

import numpy as np


class FragmentCache:
    def __init__(self, max_bytes=64 * 1024 * 1024):
        if max_bytes < 0:
            raise ValueError("Cache budget cannot be negative")
        self.max_bytes = max_bytes
        self.bytes = 0
        self.hits = self.misses = 0
        self.entries = OrderedDict()

    def get(self, path):
        key = str(path)
        if key in self.entries:
            self.hits += 1
            self.entries.move_to_end(key)
            return self.entries[key]
        self.misses += 1
        # NpzFile.__getitem__ decompresses an entire array each time. Materialize
        # each member once, then slice it; never keep open ZIP/file handles.
        with np.load(path, allow_pickle=False) as source:
            arrays = {
                k: source[k]
                for k in ("probability", "valid", "plane_indices", "soma")
                if k in source
            }
        size = sum(a.nbytes for a in arrays.values())
        for array in arrays.values():
            array.flags.writeable = False
        if size <= self.max_bytes:
            while self.bytes + size > self.max_bytes:
                _, evicted = self.entries.popitem(last=False)
                self.bytes -= sum(a.nbytes for a in evicted.values())
            self.entries[key] = arrays
            self.bytes += size
        return arrays
