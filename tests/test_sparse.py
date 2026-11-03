import zlib

from yaojian.sparse import lexical_sparse_vector


def test_sparse_deterministic():
    text = "民事主体从事民事活动应当遵循诚信原则"
    v1 = lexical_sparse_vector(text)
    v2 = lexical_sparse_vector(text)
    assert v1 == v2
    assert len(v1["indices"]) == len(v1["values"])
    assert len(v1["indices"]) > 0


def test_sparse_term_frequency_and_crc():
    v = lexical_sparse_vector("合同 合同 合同 无效")
    # jieba splits on whitespace too; verify indices are crc32 values
    for idx in v["indices"]:
        assert 0 <= idx < 2**32
    # '合同' appears 3 times -> its value should be 3.0
    target = zlib.crc32("合同".encode("utf-8"))
    assert v["values"][v["indices"].index(target)] == 3.0


def test_sparse_drops_punctuation():
    v = lexical_sparse_vector("！！！。。。")
    assert v["indices"] == []
