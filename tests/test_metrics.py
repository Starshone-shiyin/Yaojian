from yaojian.eval.metrics import (
    acceptable_hit_at_10,
    case_metrics,
    expected_key,
    normalize_law_name,
    result_key,
)


def E(law, no=None, label=None):
    return expected_key({"law_name": law, "article_no": no, "article_label": label})


def H(law, no, label=""):
    return result_key(law, no, label)


def test_normalize_law_name():
    assert normalize_law_name("中华人民共和国个人信息保护法") == "中华人民共和国个人信息保护法"
    assert normalize_law_name("信息安全技术 个人信息安全规范 GB/T 35273-2020") == "信息安全技术个人信息安全规范"
    assert normalize_law_name(" 某法  GB_12345") == "某法"


def test_recall_and_hit():
    expected = [E("法A", 1), E("法A", 2), E("法A", 3), E("法A", 4)]
    hits = [H("法A", 1), H("法B", 9), H("法A", 3), H("法C", 1), H("法D", 1)]
    m = case_metrics(expected, hits)
    assert m.recall_at_5 == 0.5
    assert m.recall_at_10 == 0.5
    assert m.hit_at_5 == 1.0
    assert m.mrr_at_10 == 1.0


def test_mrr_first_hit_rank():
    m = case_metrics([E("法A", 5)], [H("法B", 1), H("法A", 5)])
    assert m.mrr_at_10 == 0.5
    assert m.recall_at_5 == 1.0


def test_duplicate_hits_count_once():
    expected = [E("法A", 1), E("法A", 2)]
    hits = [H("法A", 1)] * 10
    m = case_metrics(expected, hits)
    assert m.recall_at_5 == 0.5
    assert m.recall_at_10 == 0.5


def test_no_hits():
    m = case_metrics([E("法A", 1)], [H("法B", 2)])
    assert m.recall_at_5 == 0.0 and m.mrr_at_10 == 0.0 and m.hit_at_5 == 0.0


def test_sub_article_does_not_match_plain_article_no():
    # hit on 第二百五十三条之一 must NOT satisfy expected article_no=253
    m = case_metrics([E("刑法", 253)], [H("刑法", 253, "第二百五十三条之一")])
    assert m.recall_at_10 == 0.0
    assert m.hit_at_5 == 0.0


def test_plain_article_still_matches_plain_expected():
    m = case_metrics([E("刑法", 253)], [H("刑法", 253, "第二百五十三条")])
    assert m.recall_at_5 == 1.0


def test_expected_with_label_matches_sub_article():
    m = case_metrics(
        [E("刑法", label="第二百五十三条之一")],
        [H("刑法", 253, "第二百五十三条之一")],
    )
    assert m.recall_at_5 == 1.0
    assert m.mrr_at_10 == 1.0


def test_acceptable_hit_at_10():
    expected = [E("法A", 1)]
    acceptable = [E("法A", 99)]
    # only acceptable item hit -> acceptable_hit 1, recall stays 0
    hits = [H("法A", 99)]
    assert acceptable_hit_at_10(expected, acceptable, hits) == 1.0
    assert case_metrics(expected, hits).recall_at_10 == 0.0
    # nothing hit
    assert acceptable_hit_at_10(expected, acceptable, [H("法B", 1)]) == 0.0
    # acceptable item beyond rank 10 doesn't count
    assert acceptable_hit_at_10(expected, acceptable, [H("法B", i) for i in range(10)] + [H("法A", 99)]) == 0.0
