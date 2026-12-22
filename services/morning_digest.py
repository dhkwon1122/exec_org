"""지정 수신자에게 매일 아침 업무 진행 브리핑을 보낸다.

맨 위는 '업무별 진행 브리핑' — 마감이 지났거나 7일 안에 마감이거나 중요 표시한 미완료 업무마다
지금 어디까지 왔는지·다음 할 일·위험(늦음, 오래 기록 없음)을 정리한다. 재료는 업무 요약(task_summary)과 최근 기록.
AI 를 쓰면 AI 가 문장으로 다듬고, 끄거나 실패하면 기록을 그대로 정리한다(실패 사유도 한 줄).
그 아래에 마감 지남·오늘·7일 내·중요·전날 완료·전날 기록 목록이 이어진다.
"""

import html
import logging
import os
import re
import threading
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from services import db, llm, mailer, outbox, store
from services.db import (
    HistoryEntry,
    HistoryTask,
    MorningDigestConfig,
    MorningDigestDelivery,
    OutboundMail,
    Task,
)

log = logging.getLogger(__name__)
_started = False
LIMIT = 100
# 발송 중 바뀌면 그날 발송을 멈출 설정 — 수정한 사람·시작일 같은 기록용 값은 비교하지 않는다.
SEND_KEYS = ('enabled', 'recipients', 'send_time', 'timezone', 'weekdays_only', 'app_url', 'ai_summary')
AI_INPUT_CHARS = 16000  # AI 에게 넘길 재료 글자 수 상한 (많으면 앞부분만)
FOCUS_LIMIT = 15  # 브리핑할 업무 수 (급한 순)
RECENT_RECORDS = 4  # 업무마다 넣을 최근 기록 수
IDLE_DAYS = 7  # 이만큼 새 기록이 없으면 '확인 필요'


def settings():
    with db.SessionLocal() as s:
        row = s.get(MorningDigestConfig, 1)
        return {
            'enabled': bool(row and row.enabled),
            'recipients': row.recipients if row else '',
            'send_time': (row.send_time or '07:00') if row else '07:00',
            'timezone': (row.timezone or 'Asia/Seoul') if row else 'Asia/Seoul',
            'weekdays_only': bool(row and row.weekdays_only),
            'app_url': row.app_url if row else os.environ.get('APP_PUBLIC_URL', ''),
            'updated_by': row.updated_by if row else '',
            'active_from': (row.active_from or '') if row else '',
            'ai_summary': True if row is None or row.ai_summary is None else bool(row.ai_summary),
        }


def save(values, by='', now=None):
    recipients, bad = outbox.parse_addrs(values.get('recipients') or '')
    if bad:
        raise ValueError('수신 주소를 확인하세요: ' + ', '.join(bad))
    at = str(values.get('send_time') or '07:00')
    try:
        parsed = time.fromisoformat(at)
        if len(at) != 5 or parsed.tzinfo:
            raise ValueError()
        zone = str(values.get('timezone') or 'Asia/Seoul')
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError('발송 시간(HH:MM)과 시간대를 확인하세요.') from None
    app_url = validate_app_url(values.get('app_url'))
    enabled = bool(values.get('enabled'))
    if enabled and (not recipients or not app_url):
        raise ValueError('예약 발송을 켜려면 수신자와 앱 접속 주소를 입력하세요.')
    if enabled and not mailer.is_configured():
        raise ValueError(
            '서버에 메일 API 설정을 먼저 적용하세요 (.env.example의 메일 보내기).'
        )
    now = now or datetime.now(timezone.utc)
    with db.transaction() as s:
        row = s.get(MorningDigestConfig, 1)
        if row is None:
            row = MorningDigestConfig(id=1)
            s.add(row)
        if enabled and (
            not row.enabled
            or not row.active_from
            or row.send_time != at
            or row.timezone != zone
        ):
            row.active_from = _first_day(now, at, zone)
        row.enabled, row.recipients, row.send_time, row.timezone = (
            enabled,
            ', '.join(recipients),
            at,
            zone,
        )
        row.weekdays_only = bool(values.get('weekdays_only'))
        row.ai_summary = 1 if values.get('ai_summary', True) else 0
        row.app_url, row.updated_by = app_url, by
    return settings()


def _first_day(now, at, zone):
    """켜거나 발송 시각을 바꾼 시점에 오늘 발송 시각이 이미 지났으면 다음 날부터 보낸다."""
    local = now.astimezone(ZoneInfo(zone))
    day = local.date() + timedelta(days=1 if local.strftime('%H:%M') >= at else 0)
    return day.isoformat()


def validate_app_url(value):
    app_url = str(value or '').strip().rstrip('/')
    try:
        split = urlsplit(app_url)
        if app_url and (
            split.scheme not in ('http', 'https')
            or not split.netloc
            or split.username
            or split.password
            or split.query
            or split.fragment
        ):
            raise ValueError()
    except ValueError:
        raise ValueError(
            '앱 주소는 로그인 화면을 열 수 있는 http(s) 주소로 입력하세요.'
        ) from None
    return app_url


def _wall_window(day, zone):
    # 기존 DB는 TZ 환경변수의 로컬 시각을 naive datetime으로 보존한다.
    database_zone = (
        ZoneInfo(os.environ['TZ'])
        if os.environ.get('TZ')
        else datetime.now().astimezone().tzinfo
    )
    begin = datetime.combine(day, time.min, tzinfo=ZoneInfo(zone))
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(zone))
    return begin.astimezone(database_zone).replace(tzinfo=None), end.astimezone(
        database_zone
    ).replace(tzinfo=None)


def preview(day=None, config=None):
    config = config or settings()
    day = (
        day
        or datetime.now(timezone.utc).astimezone(ZoneInfo(config['timezone'])).date()
    )
    if isinstance(day, str):
        day = date.fromisoformat(day)
    yesterday = day - timedelta(days=1)
    begin, end = _wall_window(yesterday, config['timezone'])
    base = validate_app_url(config['app_url'])
    with db.SessionLocal() as s:
        hist = list(
            s.scalars(
                select(HistoryEntry)
                .where(
                    or_(
                        HistoryEntry.entry_type.notin_(store.AUTO_ENTRY_TYPES),
                        HistoryEntry.entry_type == '상태변경',
                    ),
                    or_(
                        (HistoryEntry.occurred_at >= begin)
                        & (HistoryEntry.occurred_at < end),
                        (HistoryEntry.created_at >= begin)
                        & (HistoryEntry.created_at < end),
                        (HistoryEntry.updated_at >= begin)
                        & (HistoryEntry.updated_at < end),
                    ),
                )
                .order_by(HistoryEntry.occurred_at.desc(), HistoryEntry.id.desc())
                .limit(LIMIT + 1)
            )
        )
        done = list(
            s.scalars(
                select(Task)
                .where(Task.done_at >= begin, Task.done_at < end, Task.status == '완료')
                .order_by(Task.done_at.desc())
                .limit(LIMIT + 1)
            )
        )
        active = select(Task).where(Task.status != '완료')
        today_due = list(
            s.scalars(
                active.where(
                    or_(
                        Task.due_date == day.isoformat(),
                        Task.start_date == day.isoformat(),
                    )
                )
                .order_by(Task.due_date, Task.id)
                .limit(LIMIT + 1)
            )
        )
        today_ids = {t.id for t in today_due}
        overdue = list(
            s.scalars(
                active.where(
                    Task.due_date != '',
                    Task.due_date < day.isoformat(),
                    Task.id.notin_(today_ids or [0]),
                )
                .order_by(Task.due_date, Task.id)
                .limit(LIMIT + 1)
            )
        )
        soon = list(
            s.scalars(
                active.where(
                    Task.due_date > day.isoformat(),
                    Task.due_date <= (day + timedelta(days=7)).isoformat(),
                    Task.id.notin_(today_ids or [0]),
                )
                .order_by(Task.due_date, Task.id)
                .limit(LIMIT + 1)
            )
        )
        important = list(
            s.scalars(
                active.where(Task.important.is_(True))
                .order_by(Task.due_date == '', Task.due_date, Task.id)
                .limit(LIMIT + 1)
            )
        )
        focus = _focus_tasks(day, overdue, today_due, important, soon)
        facts = [_task_facts(s, t, why, day) for t, why in focus]
    briefing, ai_error = _briefing(facts, day, use_ai=config.get('ai_summary', True))

    def task_rows(rows):
        return [
            {
                'title': ('★ ' if t.important else '') + t.title,
                'detail': f'{t.status} · 담당 {t.owner or "미지정"} · 시작 {t.start_date or "-"} · 마감 {t.due_date or "-"}',
                'href': f'{base}/task/{t.id}',
            }
            for t in rows[:LIMIT]
        ]

    history_rows = []
    for h in hist[:LIMIT]:
        event_day = h.occurred_at.strftime('%Y-%m-%d') if h.occurred_at else ''
        history_rows.append(
            {
                'title': f'[{h.entry_type}] {h.title or h.content[:120]}',
                'detail': (h.summary or h.content)[:600]
                + (
                    f' · 기록 일자 {event_day}'
                    if event_day != yesterday.isoformat()
                    else ''
                ),
                'href': f'{base}/history/{h.id}',
            }
        )
    # 브리핑 아래 목록 — 챙길 업무 먼저, 전날 기록은 맨 끝
    groups = [
        (title, task_rows(rows), len(rows) > LIMIT)
        for title, rows in [
            ('마감이 지난 미완료 업무', overdue),
            ('오늘 마감·시작하는 업무', today_due),
            ('다가오는 마감 (7일)', soon),
            ('중요 업무', important),
            ('전날 완료한 업무', done),
        ]
    ]
    groups.append(('전날 진행·입력·수정한 기록', history_rows, len(hist) > LIMIT))
    subject = (f'[업무 브리핑] {day.isoformat()} · 마감 지남 {min(len(overdue), LIMIT)} · '
               f'7일 내 마감 {min(len(today_due) + len(soon), LIMIT)} · 중요 {min(len(important), LIMIT)}')
    text = [
        subject,
        f'전체 업무 기준 · {config["timezone"]} · 전날 {yesterday.isoformat()}',
        '업무 상태·미완료 여부는 생성 시점 기준입니다. 기한은 지정된 업무 날짜를 따릅니다.',
        '',
        '업무별 진행 브리핑' + (' (AI)' if briefing['ai'] else ''),
        briefing['text'] or '- 마감이 지났거나 7일 안에 마감이거나 중요 표시한 미완료 업무가 없습니다.',
        '',
    ]
    body = [
        f'<h2>{html.escape(subject)}</h2>',
        '<p>마감이 지났거나 곧 마감인 업무, 중요 업무의 진행 상황입니다. 아래에 전체 목록이 이어집니다.</p>',
        '<h3>업무별 진행 브리핑' + (' (AI)' if briefing['ai'] else '') + '</h3>',
        _summary_html(briefing['text'], base) if briefing['text'] else
        '<p>마감이 지났거나 7일 안에 마감이거나 중요 표시한 미완료 업무가 없습니다.</p>',
    ]
    if briefing['ai']:
        body.append('<p style="color:#888;font-size:12px">업무 요약·최근 기록을 AI 가 읽고 정리한 것입니다. '
                    '업무 번호를 누르면 원문으로 갑니다.</p>')
    if ai_error:
        text += [f'(AI 브리핑을 만들지 못해 기록을 그대로 정리했습니다: {ai_error})', '']
        body.append('<p style="color:#888;font-size:12px">AI 브리핑을 만들지 못해 기록을 그대로 정리했습니다: '
                    f'{html.escape(ai_error)}</p>')
    for title, items, limited in groups:
        text += [title] + [
            f'- {r["title"]} — {r["detail"]}\n  {r["href"]}' for r in items
        ]
        body += [f'<h3>{html.escape(title)}</h3>', '<ul>']
        for r in items:
            body.append(
                f'<li><a href="{html.escape(r["href"], quote=True)}">{html.escape(r["title"])}</a>'
                f'<br>{html.escape(r["detail"])}</li>'
            )
        if not items:
            text.append('- 해당 항목 없음')
            body.append('<li>해당 항목 없음</li>')
        body.append('</ul>')
        if limited:
            text.append(f'※ 표시 한도 {LIMIT}건. 앱에서 전체 목록을 확인하세요.')
            body.append(f'<p>표시 한도 {LIMIT}건. 앱에서 전체 목록을 확인하세요.</p>')
        text.append('')
    return {
        'subject': subject,
        'briefing': briefing['text'],
        'ai_summary': briefing['text'] if briefing['ai'] else '',
        'ai_error': ai_error,
        'focus_ids': [f['id'] for f in facts],
        'text': '\n'.join(text),
        'table_html': ''.join(body),
        'day': day.isoformat(),
    }


# ── 업무별 진행 브리핑 ─────────────────────────────────────────────────

def _focus_tasks(day, overdue, today_due, important, soon):
    """브리핑할 업무 — 마감 지남 → 오늘 마감 → 중요 → 7일 내 마감 순, 겹치면 한 번만 (이유는 모아서)."""
    picked, why = [], {}
    for rows, label in [(overdue, None), (today_due, None), (important, '중요'), (soon, None)]:
        for t in rows:
            if t.id not in why:
                picked.append(t)
                why[t.id] = []
            if label and label not in why[t.id]:
                why[t.id].append(label)
    for t in picked:
        due = _due_label(t.due_date, day)
        if due:
            why[t.id].insert(0, due)
        if t.important and '중요' not in why[t.id]:
            why[t.id].append('중요')
        if t.start_date == day.isoformat() and t.due_date != day.isoformat():
            why[t.id].append('오늘 시작')
    return [(t, why[t.id]) for t in picked[:FOCUS_LIMIT]]


def _due_label(due, day):
    try:
        gap = (date.fromisoformat(due) - day).days
    except (TypeError, ValueError):
        return ''
    if gap < 0:
        return f'마감 {-gap}일 지남'
    if gap == 0:
        return '오늘 마감'
    return f'마감 D-{gap}' if gap <= 7 else ''


def _task_facts(s, t, why, day):
    """업무 하나를 브리핑할 재료 — 상태·담당·마감, 저장된 업무 요약, 최근 기록, 남은 하위 업무."""
    from services import task_summary
    scope = store.task_scope(t.id)
    cond = HistoryEntry.task_id.in_(scope) | HistoryEntry.id.in_(
        select(HistoryTask.history_id).where(HistoryTask.task_id.in_(scope)))
    recent = s.scalars(select(HistoryEntry).where(cond, HistoryEntry.entry_type.notin_(store.AUTO_ENTRY_TYPES))
                       .order_by(HistoryEntry.occurred_at.desc(), HistoryEntry.id.desc()).limit(RECENT_RECORDS)).all()
    open_kids = s.scalars(select(Task.title).where(Task.id.in_(scope[1:] or [0]), Task.status != '완료')
                          .order_by(Task.due_date == '', Task.due_date, Task.id).limit(5)).all()
    summary = task_summary.get(t.id) or {}
    last = recent[0].occurred_at.date() if recent and recent[0].occurred_at else None
    return {
        'id': t.id, 'title': t.title, 'why': why, 'status': t.status, 'owner': t.owner or '미지정',
        'due': t.due_date or '-',
        'overview': summary.get('overview', '') if summary.get('has') else '',
        'next': (summary.get('next') or [])[:3] if summary.get('has') else [],
        'records': [f"{h.occurred_at:%m-%d} [{h.entry_type}] {(h.title or h.summary or h.content or '')[:80]}"
                    for h in recent],
        'idle_days': (day - last).days if last else None,
        'open_subtasks': list(open_kids),
    }


def _facts_text(f):
    lines = [f"## #{f['id']} {f['title']} [{' · '.join(f['why'])}]",
             f"- 상태 {f['status']} · 담당 {f['owner']} · 마감 {f['due']}"
             + (f" · 마지막 기록 {f['idle_days']}일 전" if f['idle_days'] is not None else ' · 기록 없음')]
    if f['overview']:
        lines.append(f"- 업무 요약: {f['overview'][:400]}")
    lines += [f'- 기록 {r}' for r in f['records']]
    if f['open_subtasks']:
        lines.append('- 남은 하위 업무: ' + ', '.join(f['open_subtasks']))
    if f['next']:
        lines.append('- 남은 일: ' + ', '.join(f['next']))
    return '\n'.join(lines)


def _plain_briefing(facts):
    """AI 없이 — 업무마다 지금 상태·최근 진행·다음 할 일을 기록 그대로."""
    out = []
    for f in facts:
        out.append(f"## #{f['id']} {f['title']} [{' · '.join(f['why'])}]")
        progress = f['overview'] or (f['records'][0] if f['records'] else '진행 기록 없음')
        out.append(f"- 진행: {progress[:300]} (담당 {f['owner']}, {f['status']})")
        nxt = f['next'] or f['open_subtasks'][:3]
        if nxt:
            out.append('- 다음: ' + ', '.join(nxt))
        if f['idle_days'] is None or f['idle_days'] >= IDLE_DAYS:
            out.append('- 확인 필요: ' + ('진행 기록 없음' if f['idle_days'] is None
                                        else f"{f['idle_days']}일째 새 기록 없음"))
    return '\n'.join(out)


AI_SYSTEM = """너는 임원조직 담당 부서의 업무 비서다. 아침에 팀장이 읽을 업무 진행 브리핑을 쓴다.
대상은 마감이 지났거나 곧 마감이거나 중요 표시한 미완료 업무다. 주어진 자료에 있는 사실만 쓰고 지어내지 않는다.
한국어 개조식(명사형으로 끝맺음)으로 짧게 쓴다.

형식 (다른 말은 쓰지 않는다):
## 한눈에
- 오늘 가장 먼저 챙길 것과 전체 흐름 2~3줄
## #번호 업무명 [자료의 대괄호 안 표시 그대로]
- 진행: 지금 어디까지 왔는지 (최근 기록·업무 요약 근거, 날짜가 있으면 함께) 1~2줄
- 다음: 남은 일·다음 단계 1줄
- 위험: 마감 대비 늦거나 오래 기록이 없거나 막힌 점 — 없으면 이 줄은 쓰지 않음

업무는 자료에 나온 순서(급한 순) 그대로, 자료의 모든 업무를 빠짐없이 쓴다. '## #번호 업무명'은 자료 표기 그대로 쓴다."""


def _briefing(facts, day, use_ai=True):
    """{'text', 'ai'}, 오류 — AI 를 못 쓰면 기록 그대로 정리한 글 (오류가 있으면 그 사유)."""
    if not facts:
        return {'text': '', 'ai': False}, ''
    plain = _plain_briefing(facts)
    if not use_ai or not llm.is_configured():
        return {'text': plain, 'ai': False}, ''
    src = f'오늘: {day.isoformat()}\n\n' + '\n\n'.join(_facts_text(f) for f in facts)
    if len(src) > AI_INPUT_CHARS:
        src = src[:AI_INPUT_CHARS] + '\n…(이하 생략)'
    try:
        out = llm.chat(AI_SYSTEM, src).strip()
    except llm.LLMError as e:
        log.warning('아침 브리핑 AI 정리 실패: %s', e)
        return {'text': plain, 'ai': False}, str(e)[:500]
    if not out:
        return {'text': plain, 'ai': False}, 'AI 가 빈 답을 보냈습니다.'
    return {'text': out, 'ai': True}, ''


_TASK_HEAD = re.compile(r'^#(\d+)\b')


def _summary_html(text: str, base: str = '') -> str:
    """'## 제목' / '- 항목' 글을 메일용 HTML 로 (그 밖의 줄은 문단). '## #12 …' 제목은 업무 화면 링크로."""
    out, in_list = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(('- ', '* ', '• ')):
            if not in_list:
                out.append('<ul>')
                in_list = True
            out.append(f'<li>{html.escape(line[2:].strip())}</li>')
            continue
        if in_list:
            out.append('</ul>')
            in_list = False
        if line.startswith('#'):
            head = line.lstrip('#').strip()
            m = _TASK_HEAD.match(head)
            inner = html.escape(head)
            if m and base:
                inner = f'<a href="{html.escape(base, quote=True)}/task/{m.group(1)}">{inner}</a>'
            out.append(f'<h4 style="margin:14px 0 4px">{inner}</h4>')
        else:
            out.append(f'<p>{html.escape(line)}</p>')
    if in_list:
        out.append('</ul>')
    return ''.join(out)


def deliveries(limit=14):
    with db.SessionLocal() as s:
        return [
            {
                'day': r.day,
                'status': r.status,
                'recipients': r.recipients,
                'outbound_id': r.outbound_id,
                'error': r.error or '',
            }
            for r in s.scalars(
                select(MorningDigestDelivery)
                .order_by(MorningDigestDelivery.day.desc())
                .limit(limit)
            )
        ]


def dispatch_due(now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('예약 시각은 시간대가 있는 datetime이어야 합니다.')
    config = settings()
    local = now.astimezone(ZoneInfo(config['timezone']))
    if (
        not config['enabled']
        or local.strftime('%H:%M') < config['send_time']
        or (config['weekdays_only'] and local.weekday() >= 5)
        or local.date().isoformat() < config['active_from']
        or not mailer.is_configured()
    ):
        return False
    day = local.date().isoformat()
    try:
        with db.transaction() as s:
            s.add(
                MorningDigestDelivery(
                    day=day,
                    status='preparing',
                    recipients=config['recipients'],
                    timezone=config['timezone'],
                    started_at=db._now(),
                )
            )
    except IntegrityError:
        return False  # 날짜 PK로 여러 프로세스·재시작의 중복 발송을 막는다.
    try:
        message = preview(local.date(), config)
        latest = settings()
        if any(latest[k] != config[k] for k in SEND_KEYS) or not latest['enabled']:
            raise ValueError('요약 생성 중 발송 설정이 변경되어 발송하지 않았습니다.')
        with db.transaction() as s:
            s.execute(
                update(MorningDigestDelivery)
                .where(MorningDigestDelivery.day == day)
                .values(status='sending')
            )
        sent = outbox.send(
            config['recipients'],
            message['subject'],
            table_html=message['table_html'],
            related_kind='morning_digest',
            related_id=day,
            by='아침 요약 예약 발송',
        )
        status, error, outbound_id = 'sent', '', sent['id']
    except (
        Exception
    ) as exc:  # 원격 API timeout은 이미 전달됐을 수도 있어 자동 재시도하지 않는다.
        log.exception('아침 요약 발송 실패 %s', day)
        status, error = 'failed', str(exc)[:1000]
        with db.SessionLocal() as s:
            existing = s.scalar(
                select(OutboundMail)
                .where(
                    OutboundMail.related_kind == 'morning_digest',
                    OutboundMail.related_id == day,
                )
                .order_by(OutboundMail.id.desc())
                .limit(1)
            )
            outbound_id = existing.id if existing else None
    with db.transaction() as s:
        s.execute(
            update(MorningDigestDelivery)
            .where(MorningDigestDelivery.day == day)
            .values(
                status=status,
                error=error,
                outbound_id=outbound_id,
                finished_at=db._now(),
            )
        )
    return True


def start():
    global _started
    # 메일 설정은 서버가 켜진 뒤에 할 수도 있으니 여기서는 보지 않는다 — dispatch_due 가 매번 확인한다.
    if _started or os.environ.get('MORNING_DIGEST_WORKER', '1') == '0':
        return False
    _started = True

    def loop():
        while True:
            try:
                dispatch_due()
            except Exception:
                log.exception('아침 요약 예약 확인 실패')
            threading.Event().wait(30)

    threading.Thread(target=loop, name='morning-digest', daemon=True).start()
    return True
