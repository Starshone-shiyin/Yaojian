import re
import zlib
from collections import Counter

import jieba

_WS_PUNCT = re.compile(r"^[\s　\W_]+$")


def lexical_sparse_vector(text: str) -> dict[str, list]:
    """Deterministic lexical sparse vector shared by docs and queries.

    index = crc32(token), value = term frequency. Qdrant applies IDF at
    query time (sparse vector config modifier=IDF), so no encoder state
    needs to be kept in sync.
    """
    tokens = [t for t in jieba.lcut(text) if t and not _WS_PUNCT.match(t)]
    counts = Counter(tokens)
    indices = [zlib.crc32(t.encode("utf-8")) for t in counts]
    values = [float(c) for c in counts.values()]
    return {"indices": indices, "values": values}
