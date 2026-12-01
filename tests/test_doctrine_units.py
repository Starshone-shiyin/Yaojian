import pytest

from yaojian.doctrine.units import chapter_number, extract_units


@pytest.mark.parametrize('title,number', [('第四章 履行', 4), ('第三十二章 利得', 32), ('第12章 买卖', 12)])
def test_chapter_number(title, number):
    assert chapter_number(title) == number


def test_units_are_local_and_anchors_round_trip():
    text = '''# 第四章 履行
## 第一节 定义
自写的测试段落 [[书|第2-3页]]
> [!quote]- 法条
> 法条原文
> [!note]- 提醒
> 自写的编者提示
## 复习整理
不计入正文覆盖的汇总
> [!question]- 自测题
> 手写问题
> [!success]- 参考
> 手写答案 [[书|第4页]]
> 进一步解释
'''
    units = extract_units(text)
    assert len(units) == 3
    assert units[0]['pages'] == [2, 3]
    assert units[1]['source_type_hint'] == '编者'
    assert units[2]['role_hint'] == '自测'
    assert '进一步解释' in units[2]['context']
    assert len({u['id'] for u in units}) == len(units)


def test_question_requires_answer():
    with pytest.raises(ValueError, match='question without success'):
        extract_units('# 第四章 测试\n> [!question]- 测试\n> 问题')


def test_explicit_textbook_case_keeps_textbook_attribution():
    units = extract_units('# 第二十一章 建设工程\n> [!example]- 教材案例21.1\n> 手写案例 [[书|第10页]]')
    assert units[0]['source_type_hint'] == '教材'
    assert units[0]['role_hint'] is None
    assert units[0]['pages'] == [10]


def test_explicit_textbook_footnote_keeps_footnote_attribution():
    units = extract_units('# 第二十二章 运输\n> [!note]- 教材脚注①\n> 手写引注 [[书|第11页]]')
    assert units[0]['source_type_hint'] == '教材脚注'
    assert units[0]['pages'] == [11]


def test_ambiguous_heading_rejected():
    with pytest.raises(ValueError, match='ambiguous'):
        extract_units('# 第四章 测试\n## 标题\n第一段\n## 标题\n第二段')
