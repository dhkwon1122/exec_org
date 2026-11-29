"""AI 할 일 제목 — 개조식 명사형 ('~ 회신', '~ 작성')."""
import pytest

from services import llm, mailbox, task_summary


@pytest.mark.parametrize('raw, want', [
    ('예산안 수정본을 회신하기', '예산안 수정본 회신'),
    ('3분기 실적 보고서를 작성해야 함.', '3분기 실적 보고서 작성'),
    ('회의 자료 송부 바랍니다', '회의 자료 송부'),
    ('검토 결과 공유해 주시기 바랍니다', '검토 결과 공유'),
    ('인사 평가 일정 확정한다', '인사 평가 일정 확정'),
    ('다음 주 출장 준비하세요', '다음 주 출장 준비'),
    ('자료를 보내기', '자료 송부'),
    ('결과 알리기', '결과 안내'),
    ('검토 요망', '검토'),
    ('보고서 작성', '보고서 작성'),
    ('추가 인력 필요', '추가 인력 필요'),  # 뜻이 바뀌는 끝말은 그대로
    ('하기', '하기'),
])
def test_noun_style(raw, want):
    assert llm.noun_style(raw) == want


def test_prompts_ask_for_noun_style_and_results_are_normalized(monkeypatch):
    assert '개조식 명사형' in llm.ANALYZE_USER and '동사로 끝나는' not in llm.ANALYZE_USER
    assert '개조식 명사형' in mailbox.CLASSIFY_SYSTEM and '동사로 끝나는' not in mailbox.CLASSIFY_SYSTEM
    assert '개조식 명사형' in task_summary.USER
    assert llm._clean_todos([{'title': '보고서를 작성하기', 'due': '2026-12-01'}])[0]['title'] == '보고서 작성'
    assert mailbox._clean_tasks([{'title': '자료 회신해 주세요'}])[0]['title'] == '자료 회신'
