"""보고가 목표인 업무 — 어디까지 보고했는지 단계로 챙긴다.

단계(아래로 갈수록 위로 올라가는 보고): 그룹장 → 팀장 → 원장 → 부문(파트장) → 부문(그룹장) → 부문(팀장) → 대표이사 → 실
- 업무마다 목표 단계(report_target)를 정하면 '보고 업무'가 된다. 비우면 보고 업무가 아니다.
- 단계마다 보고한 날을 남긴다(report_log {단계: 날짜}). 모든 단계를 다 거치지 않아도 된다 — 가장 높이 올라간
  단계가 '지금 단계', 그 위 목표까지 남은 첫 단계가 '다음 단계'.
- 보고를 남기면 업무 이력에 '보고' 기록도 함께 남는다(날짜·메모).
- 보고를 올려 두고 피드백을 기다리는 중이면 '대기'로 단계만 남긴다(report_log['_wait'] {단계: 올린 날}).
  그 단계 보고를 남기면(피드백을 받으면) 대기는 지워진다.
"""
import json
from datetime import date

from services import db, store
from services.db import Task

STAGES = ['그룹장', '팀장', '원장', '부문(파트장)', '부문(그룹장)', '부문(팀장)', '대표이사', '실']
WAIT = '_wait'  # report_log 안 — 보고 올리고 피드백 기다리는 단계 {단계: 올린 날}


def _rank(stage: str) -> int:
    return STAGES.index(stage) if stage in STAGES else -1


def progress(task: dict) -> dict | None:
    """보고 업무면 {'target', 'reached': {단계: 날짜}, 'waiting': {단계: 올린 날}, 'current', 'current_date', 'next',
    'done', 'stages': [{'stage', 'date', 'wait', 'state': reached/waiting/skipped/next/todo/beyond}]}
    — 보고 업무가 아니면 None."""
    target = task.get('report_target') or ''
    if target not in STAGES:
        return None
    log = task.get('report_log') or {}
    reached = {k: v for k, v in log.items() if k in STAGES}
    wait = log.get(WAIT) if isinstance(log.get(WAIT), dict) else {}
    waiting = {k: v for k, v in wait.items() if k in STAGES and k not in reached}
    top = max((_rank(k) for k in reached), default=-1)
    current = STAGES[top] if top >= 0 else ''
    t = _rank(target)
    nxt = next((s for s in STAGES[top + 1:t + 1]), '') if top < t else ''
    stages = []
    for i, s in enumerate(STAGES):
        if s in reached:
            state = 'reached'
        elif s in waiting:
            state = 'waiting'  # 보고 올리고 피드백 기다리는 중
        elif i < top:
            state = 'skipped'  # 위 단계로 이미 올라감
        elif s == nxt:
            state = 'next'
        elif i <= t:
            state = 'todo'
        else:
            state = 'beyond'
        stages.append({'stage': s, 'date': reached.get(s, ''), 'wait': waiting.get(s, ''), 'state': state})
    return {'target': target, 'reached': reached, 'waiting': waiting, 'current': current, 'current_date': reached.get(current, ''),
            'next': nxt, 'done': top >= t, 'stages': stages}


def label(task: dict) -> str:
    """목록에 붙일 짧은 글 — '팀장까지 보고 · 다음 원장 (목표 대표이사)', 기다리는 중이면
    '팀장까지 보고 · 원장 대기 중 (12-10 올림) (목표 대표이사)'."""
    p = progress(task)
    if p is None:
        return ''
    if p['done']:
        return f"{p['target']} 보고 완료"
    head = f"{p['current']}까지 보고" if p['current'] else '보고 전'
    if p['waiting']:
        return f"{head} · {wait_text(p)} (목표 {p['target']})"
    return f"{head} · 다음 {p['next']} (목표 {p['target']})"


def wait_text(p: dict) -> str:
    """'실 대기 중 (12-10 올림)' — 기다리는 단계가 여럿이면 쉼표로 (높은 단계 먼저)."""
    return ', '.join(f"{k} 대기 중 ({v[5:]} 올림)" for k, v in
                     sorted(p['waiting'].items(), key=lambda kv: -_rank(kv[0])))


def _save(task_id: int, **fields) -> dict:
    with db.SessionLocal() as s:
        t = s.get(Task, task_id)
        if t is None:
            raise ValueError('업무를 찾을 수 없습니다.')
        for k, v in fields.items():
            setattr(t, k, v)
        s.commit()
    return store.get_task(task_id)


def set_target(task_id: int, target: str, by: str = '') -> dict:
    """목표 단계 정하기 — '' 이면 보고 업무에서 뺀다(남긴 보고 날짜는 그대로 둔다)."""
    target = (target or '').strip()
    if target and target not in STAGES:
        raise ValueError('알 수 없는 보고 단계입니다.')
    t = store.get_task(task_id)
    if t is None:
        raise ValueError('업무를 찾을 수 없습니다.')
    if t['report_target'] == target:
        return t
    store.add_history(task_id, f"보고 목표: {t['report_target'] or '없음'} → {target or '없음'}", '상태변경', author=by)
    return _save(task_id, report_target=target)


def mark(task_id: int, stage: str, day: str = '', by: str = '', note: str = '', record: bool = True) -> dict:
    """그 단계에 보고했다고 남긴다 (날짜 기본 오늘) — 업무 이력에 '보고' 기록도 (record=False 면 기록은 부르는
    쪽이 따로 남긴다 — 일정의 보고 기록)."""
    if stage not in STAGES:
        raise ValueError('보고 단계를 고르세요.')
    day = _day_of(day)
    t = store.get_task(task_id)
    if t is None:
        raise ValueError('업무를 찾을 수 없습니다.')
    log = dict(t['report_log'])
    log[stage] = day
    wait = {k: v for k, v in (log.get(WAIT) or {}).items() if k != stage}  # 피드백을 받았으니 대기는 지운다
    if wait:
        log[WAIT] = wait
    else:
        log.pop(WAIT, None)
    fields = {'report_log': json.dumps(log, ensure_ascii=False)}
    if not t['report_target']:  # 목표 없이 보고부터 남기면 그 단계를 목표로
        fields['report_target'] = stage
    if record:
        content = f'{stage} 보고' + (f'\n\n{note.strip()}' if (note or '').strip() else '')
        store.add_history(task_id, content, '보고', author=by, occurred_at=f'{day} 09:00', title=f'{stage} 보고')
    return _save(task_id, **fields)


def _day_of(day: str) -> str:
    day = (day or date.today().isoformat())[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValueError('보고한 날을 확인하세요 (YYYY-MM-DD).') from None
    return day


def mark_wait(task_id: int, stage: str, day: str = '', by: str = '', note: str = '') -> dict:
    """그 단계에 보고를 올려 두고 피드백을 기다리는 중 — 단계만 남긴다 (날짜 기본 오늘). 업무 이력에도
    '○○ 보고 올림 (대기)' 기록. 목표가 없으면 그 단계를 목표로."""
    if stage not in STAGES:
        raise ValueError('보고 단계를 고르세요.')
    day = _day_of(day)
    t = store.get_task(task_id)
    if t is None:
        raise ValueError('업무를 찾을 수 없습니다.')
    log = dict(t['report_log'])
    wait = dict(log.get(WAIT) or {})
    wait[stage] = day
    log[WAIT] = wait
    fields = {'report_log': json.dumps(log, ensure_ascii=False)}
    if not t['report_target']:
        fields['report_target'] = stage
    content = f'{stage} 보고 올림 — 피드백 대기' + (f'\n\n{note.strip()}' if (note or '').strip() else '')
    store.add_history(task_id, content, '보고', author=by, occurred_at=f'{day} 09:00', title=f'{stage} 보고 올림 (대기)')
    return _save(task_id, **fields)


def record_from_mail(mail_id: int, task_id: int, stage: str, wait: bool = False, by: str = '') -> dict:
    """받은 메일(서면 보고)로 업무의 보고 단계를 남긴다 — 날짜는 메일 날짜, 메모는 메일 제목.
    wait=True 면 '대기'(보고 올리고 피드백 기다리는 중), 아니면 그 단계 보고. 메일이 그 업무에 연결돼 있지 않으면
    먼저 연결한다 (메일 원문이 업무 기록으로 남는다)."""
    from services import mailbox  # mailbox 가 store 를 쓰므로 여기서
    m = mailbox.get_mail(mail_id)
    if m is None:
        raise ValueError('메일을 찾을 수 없습니다.')
    if task_id not in m['task_ids']:
        mailbox.link_task(mail_id, task_id, by)
    day = (m['mail_date'] or '')[:10]
    note = f"서면 보고 메일: {m['subject']}"
    return (mark_wait if wait else mark)(task_id, stage, day, by, note)


def unmark_wait(task_id: int, stage: str) -> dict:
    """대기 표시를 지운다 (이력 기록은 그대로)."""
    t = store.get_task(task_id)
    if t is None:
        raise ValueError('업무를 찾을 수 없습니다.')
    log = dict(t['report_log'])
    wait = {k: v for k, v in (log.get(WAIT) or {}).items() if k != stage}
    if wait:
        log[WAIT] = wait
    else:
        log.pop(WAIT, None)
    return _save(task_id, report_log=json.dumps(log, ensure_ascii=False))


def unmark(task_id: int, stage: str) -> dict:
    """잘못 남긴 단계 보고를 지운다 (이력의 '보고' 기록은 그대로 — 필요하면 이력에서 지운다)."""
    t = store.get_task(task_id)
    if t is None:
        raise ValueError('업무를 찾을 수 없습니다.')
    log = {k: v for k, v in t['report_log'].items() if k != stage}
    return _save(task_id, report_log=json.dumps(log, ensure_ascii=False))


def overview(include_done: bool = False) -> list[dict]:
    """보고 업무 — 끝나지 않은 업무 중 목표 단계가 있는 것. [{'task', 'progress'}] 피드백 대기 먼저, 다음 단계 순(낮은 단계 먼저),
    같은 단계 안에서는 마지막 보고가 오래된 것 먼저."""
    out = []
    for t in store.list_tasks(status=None if include_done else store.ACTIVE_STATUSES):
        p = progress(t)
        if p and (include_done or not p['done']):
            out.append({'task': t, 'progress': p})
    out.sort(key=lambda r: (r['progress']['done'], not r['progress']['waiting'],  # 피드백 기다리는 업무 먼저
                            _rank(r['progress']['next']) if r['progress']['next'] else 99,
                            r['progress']['current_date'] or '0000'))
    return out
