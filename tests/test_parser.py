from yaojian.corpus.parser import (
    chinese_numeral_to_int,
    int_to_chinese_numeral,
    parse_text,
)


def test_chinese_numeral_basic():
    assert chinese_numeral_to_int("一") == 1
    assert chinese_numeral_to_int("十") == 10
    assert chinese_numeral_to_int("十一") == 11
    assert chinese_numeral_to_int("二十") == 20
    assert chinese_numeral_to_int("一百零五") == 105
    assert chinese_numeral_to_int("一千二百六十") == 1260


def test_chinese_numeral_roundtrip():
    for n in (1, 9, 10, 11, 20, 99, 100, 105, 110, 999, 1000, 1260):
        assert chinese_numeral_to_int(int_to_chinese_numeral(n)) == n


FIXTURE = """测试法

（2020年1月1日通过）

目　　录

　　第一章　总则

　　第二章　分则


第一章　总则

　　第一条　本法目的条款。

　　第二条　本法原则条款，
有折行的后续文字。

　　第三条　多款条文第一款。

第二款内容。

第二章　分则

　　第一百条　分则条文。

附　　则

　　第一百零一条　施行日期条款。
"""


def test_parse_articles_and_toc_skip():
    arts = parse_text(FIXTURE, "测试法", "test")
    # TOC 第一章/第二章 headings must not create fake articles;
    # articles found: 1,2,3,100,101
    assert [a.article_no for a in arts] == [1, 2, 3, 100, 101]
    assert arts[0].article_label == "第一条"
    assert "第一章 总则" in arts[0].chapter_path
    assert "第二章 分则" in arts[3].chapter_path
    assert "附则" in arts[4].chapter_path
    # folded continuation line joins into the paragraph
    assert "折行" in arts[1].text


def test_paragraph_split():
    arts = parse_text(FIXTURE, "测试法", "test")
    art3 = arts[2]
    assert len(art3.paragraphs) == 2
    assert art3.paragraphs[1].startswith("第二款")


def test_sub_article_label():
    text = "　　第一百三十四条　原条文。\n\n　　第一百三十四条之一　新增条文。\n"
    arts = parse_text(text, "刑法", "x")
    assert [a.article_label for a in arts] == ["第一百三十四条", "第一百三十四条之一"]
    assert arts[1].article_no == 134
