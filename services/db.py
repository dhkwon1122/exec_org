"""DB 연결과 테이블 정의.

EXEC_ORG_DATABASE_URL 환경변수의 DB 를 쓴다 — Docker 운영은 docker-compose.yml 의 이 앱 전용
PostgreSQL(exec-db). 없으면(개발·테스트) 프로젝트 안의 SQLite 파일(data/exec_org.db). (DATABASE_URL 은 tea-meeting-agenda 처럼 People in SAIT
사용자 DB 를 가리키므로 업무 기록 DB 로는 쓰지 않는다 — services/users.py) 테이블은 앱 시작 시 없으면 자동 생성한다.

테이블 구성
- tasks          : 업무 (상위 업무 parent_id 로 계층 구성 가능)
- history        : 업무별 이력 (메모/회의/결정/피드백/상태변경/연결 등 시간순 기록).
                   content 는 사용자가 올린 원문 그대로, title/summary/keywords 는
                   LLM 이 만든(또는 사용자가 고친) 검색용 정리본
- references_    : 업무별 참고자료 (링크/파일/메모). history_id 가 있으면 그 이력에 붙은 관련 자료
- task_links     : 업무 ↔ 업무 연결 (관련/선행/후속/파생)
- people         : 임원 (이름·직위·소속·별칭). 동향 기록의 대상
- person_career  : 임원 경력 이력 (People in SAIT 직급·소속 변천, 인사발령 — 누적)
- person_highlights  : 임원 주요 이력 (발령이력을 정리·정제한 핵심 경력)
- person_evaluations : 임원 평가 이력 (연도·종류별 — 임원종합평가, MBO 등)
- person_attributes  : 임원 추가 항목 (엑셀 업로드로 생긴 이름-값)
- schedules / schedule_imports : 원장님 일정 / 비서실 일정 메일(원문·AI 정리 결과)
- inbound_mails / mail_rules : POP3 로 받은 메일과 분류 규칙 (일정·업무 자동 반영 / 확인 추천)
- history_people : 이력 ↔ 임원 연결 (한 이력에 여러 임원). 업무 없이 임원에만 연결된 이력(동향)도 있다
- todos          : 할 일 (업무에 속하거나 단독). 이력 원문에서 AI 가 뽑은 제안을 추가할 수 있음
"""
import logging
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

from dotenv import load_dotenv
from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint, create_engine, event,
    inspect, select, text,
)
from sqlalchemy import MetaData
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker, with_loader_criteria

load_dotenv()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, 'data')
UPLOAD_DIR = os.path.join(DATA_DIR, 'uploads')

Base = declarative_base()


def _now():
    return datetime.now().replace(microsecond=0)


class Task(Base):
    __tablename__ = 'tasks'

    id = Column(Integer, primary_key=True)
    title = Column(String(300), nullable=False)
    description = Column(Text, default='')
    status = Column(String(20), nullable=False, default='진행중')
    owner = Column(String(100), default='')
    tags = Column(String(500), default='')  # 쉼표 구분
    parent_id = Column(Integer, ForeignKey('tasks.id', ondelete='SET NULL'), nullable=True)
    start_date = Column(String(10), default='')  # YYYY-MM-DD
    due_date = Column(String(10), default='')
    # 보고가 목표인 업무 (services/reporting.py) — 목표 단계(어디까지 보고해야 하나)와 단계별 보고한 날 JSON {단계: 날짜}
    report_target = Column(String(30), default='')
    report_log = Column(Text, default='')
    # 예전 '할 일'을 업무로 합치며 들어온 칸 — 담당자(사용자 DB user_id, 이름은 owner), 완료 시각,
    # 이 업무를 만든 사람, AI 가 이 업무를 제안한 이력(메모)
    assignee_id = Column(String(100), default='')
    important = Column(Boolean, default=False, index=True)  # 중요 업무 — 아침 브리핑·목록에서 먼저
    done_at = Column(DateTime, nullable=True)
    created_by = Column(String(100), default='')
    source_history_id = Column(Integer, ForeignKey('history.id', ondelete='SET NULL', use_alter=True,
                                                   name='fk_tasks_source_history'), nullable=True)
    source_mail_id = Column(Integer, nullable=True, index=True)  # 이 업무를 만든 받은 메일 (inbound_mails.id)
    source_mail_key = Column(String(64), default='')  # 생성 당시 후보의 식별값 — 제목을 고쳐도 중복 반영 방지
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)
    deleted_at = Column(DateTime, nullable=True)
    deleted_by = Column(String(100), default='')

    history = relationship('HistoryEntry', back_populates='task', foreign_keys='HistoryEntry.task_id', cascade='all, delete-orphan',
                           passive_deletes=True)
    references = relationship('Reference', back_populates='task', cascade='all, delete-orphan',
                              passive_deletes=True)
    assignee_rows = relationship('TaskAssignee', order_by='TaskAssignee.pos', cascade='all, delete-orphan',
                                 passive_deletes=True, lazy='selectin')


class TaskAssignee(Base):
    """업무 담당자 (여러 명). user_id 는 접속 가능한 사용자면 그 id, 이름만 적은 담당자면 ''.
    tasks.owner / tasks.assignee_id 에는 화면·예전 코드용으로 이름을 이은 글과 첫 user_id 를 같이 둔다."""
    __tablename__ = 'task_assignees'

    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True)
    name = Column(String(100), primary_key=True)
    user_id = Column(String(100), default='', index=True)
    pos = Column(Integer, default=0)


class HistoryEntry(Base):
    __tablename__ = 'history'

    id = Column(Integer, primary_key=True)
    # 업무에 속한 이력이면 업무 id. 임원 동향처럼 업무 없이 임원에만 연결된 이력은 None
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), nullable=True, index=True)
    # 원장님·피플팀장 일정에서 남긴 보고 기록이면 그 일정 (services/schedule_records.py)
    schedule_id = Column(Integer, ForeignKey('schedules.id', ondelete='SET NULL'), nullable=True, index=True)
    entry_type = Column(String(20), nullable=False, default='메모')
    content = Column(Text, nullable=False)  # 원문 (가공하지 않고 그대로 보존)
    author = Column(String(100), default='')
    occurred_at = Column(DateTime, default=_now)  # 실제 일이 있었던 시점(사용자가 지정 가능)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, nullable=True, onupdate=_now)  # 고친 시각 (업무 요약이 오래됐는지 볼 때)
    # 검색용 정리본 — LLM 이 채우고 사용자가 고칠 수 있다
    title = Column(String(300), default='')
    summary = Column(Text, default='')
    sections = Column(Text, default='')  # 요약 형식(services/summary_formats.py)대로 채운 칸 — JSON [{name, text}]
    keywords = Column(String(1000), default='')  # 쉼표 구분
    ai_status = Column(String(10), default='')  # '' (요청 안 함) / pending / done / failed
    ai_error = Column(Text, default='')
    ai_todos = Column(Text, default='')  # AI 가 원문에서 뽑은 할 일 제안 (JSON 배열)
    ai_token = Column(String(32), default='')  # 사용자 수정·새 요청마다 변경해 오래된 AI 응답을 차단
    ai_reference_date = Column(String(10), default='')  # 상대 기한을 해석할 때 사용한 기록 기준일
    edit_version = Column(Integer, default=0)
    deleted_at = Column(DateTime, nullable=True)
    deleted_by = Column(String(100), default='')
    deleted_with_task = Column(Integer, nullable=True)  # 업무 복원 시 함께 되돌릴 기록만 구분

    task = relationship('Task', back_populates='history', foreign_keys=[task_id])


class HistoryRevision(Base):
    __tablename__ = 'history_revisions'
    id = Column(Integer, primary_key=True)
    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), nullable=False, index=True)
    snapshot = Column(Text, nullable=False)
    actor = Column(String(100), default='')
    actor_id = Column(String(100), default='')
    action = Column(String(30), default='수정')
    created_at = Column(DateTime, default=_now)


class HistoryBookmark(Base):
    __tablename__ = 'history_bookmarks'
    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), primary_key=True)
    user_id = Column(String(100), primary_key=True)
    created_at = Column(DateTime, default=_now)


class PeopleView(Base):
    """임원 목록의 저장한 보기 — 이름 + 보일 열(JSON 목록). 만든 사람만 보거나(shared=False) 모두에게 공유."""
    __tablename__ = 'people_views'
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    columns = Column(Text, default='[]')
    owner_id = Column(String(100), default='', index=True)
    owner_name = Column(String(100), default='')
    shared = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class UserDraft(Base):
    __tablename__ = 'user_drafts'
    user_id = Column(String(100), primary_key=True)
    context = Column(String(200), primary_key=True)
    payload = Column(Text, nullable=False)
    token = Column(String(32), nullable=False)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class FollowupDecision(Base):
    __tablename__ = 'followup_decisions'
    user_id = Column(String(100), primary_key=True)
    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), primary_key=True)
    suggestion_key = Column(String(64), primary_key=True)
    status = Column(String(20), nullable=False)
    until = Column(String(10), default='')
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class FollowupConversion(Base):
    __tablename__ = 'followup_conversions'
    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), primary_key=True)
    suggestion_key = Column(String(64), primary_key=True)
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='SET NULL'), nullable=True)
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class Reference(Base):
    __tablename__ = 'references_'

    id = Column(Integer, primary_key=True)
    # 업무 없는 이력(임원 동향)에 붙은 자료는 None
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), nullable=True, index=True)
    # 특정 이력에 붙은 자료면 그 이력 id (이력을 지워도 자료는 업무 참고자료로 남는다)
    history_id = Column(Integer, ForeignKey('history.id', ondelete='SET NULL'), nullable=True, index=True)
    kind = Column(String(10), nullable=False)  # link / file / note
    title = Column(String(300), nullable=False)
    url = Column(Text, default='')
    file_name = Column(String(300), default='')  # 원래 파일명
    file_path = Column(String(500), default='')  # UPLOAD_DIR 기준 저장 경로
    note = Column(Text, default='')
    created_at = Column(DateTime, default=_now)
    # 컨플루언스 링크면 읽어 온 페이지 내용 (services/confluence.py) — content_at 이 비면 아직 안 읽음
    content = Column(Text, default='')
    content_at = Column(DateTime)
    content_error = Column(String(500), default='')
    content_summary = Column(Text, default='')  # 페이지 AI 요약 (읽은 내용이 바뀌면 다시)
    content_tries = Column(Integer, default=0)  # 읽기 연속 실패 횟수 — 쉬는 시간 재시도 간격 (confluence.retry_failed_references)
    # 올린 파일의 문서 판·AI 요약 — 메일 첨부(MailAttachment)와 같은 칸 이름 (services/doc_summary.py 가 둘을 같이 다룸)
    doc_key = Column(String(300), default='', index=True)  # 같은 문서 열쇠 (doc_versions.parse_name)
    sha256 = Column(String(64), default='')
    text = Column(Text, default='')
    text_note = Column(String(300), default='')
    text_at = Column(DateTime)
    doc_type = Column(String(50), default='')
    summary = Column(Text, default='')
    sections = Column(Text, default='')  # 문서 종류별 요약 형식의 칸 — JSON [{name, text}]
    tags = Column(String(500), default='')
    key_dates = Column(Text, default='')
    changes = Column(Text, default='')  # 같은 문서의 바로 앞 판(메일 첨부든 올린 파일이든)과 달라진 점
    analyzed_at = Column(DateTime)
    excluded = Column(Boolean, default=False)  # 참고자료 판 이력에서 뺌 (파일은 그대로)

    task = relationship('Task', back_populates='references')


class ConfluencePage(Base):
    """읽어 온 컨플루언스 페이지 (주소마다) — 같은 페이지를 거듭 부르지 않게 (services/confluence.py)."""
    __tablename__ = 'confluence_pages'

    id = Column(Integer, primary_key=True)
    url = Column(String(1000), nullable=False, unique=True)
    page_id = Column(String(30), default='', index=True)
    title = Column(String(500), default='')
    space = Column(String(100), default='')
    version = Column(Integer, default=0)
    text = Column(Text, default='')
    error = Column(String(500), default='')
    fetched_at = Column(DateTime)


class ConfluenceWatch(Base):
    """지켜보는 컨플루언스 공간·페이지 (services/confluence_watch.py). kind: space / page.
    page 이고 children 이면 그 아래 페이지들까지."""
    __tablename__ = 'confluence_watches'

    id = Column(Integer, primary_key=True)
    kind = Column(String(10), nullable=False)
    space_key = Column(String(100), default='')
    page_id = Column(String(30), default='')
    children = Column(Boolean, default=True)
    title = Column(String(500), default='')  # 컨플루언스의 공간·페이지 이름
    alias = Column(String(100), default='')  # 탭·목록에 보일 이름 (비면 title)
    url = Column(String(1000), default='')
    active = Column(Boolean, default=True)
    last_checked_at = Column(DateTime)
    last_error = Column(String(500), default='')
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class ConfluenceUpdate(Base):
    """지켜보는 곳에서 바뀐 페이지 한 판(version) — 바뀐 줄(diff)과 AI 요약, 확인 여부."""
    __tablename__ = 'confluence_updates'
    __table_args__ = (UniqueConstraint('watch_id', 'page_id', 'version', name='uq_confluence_update'),)

    id = Column(Integer, primary_key=True)
    watch_id = Column(Integer, ForeignKey('confluence_watches.id', ondelete='CASCADE'), nullable=False, index=True)
    page_id = Column(String(30), nullable=False, index=True)
    title = Column(String(500), default='')
    space = Column(String(100), default='')
    version = Column(Integer, default=1)
    modified_at = Column(String(30), default='')  # 컨플루언스가 준 시각 (ISO)
    modified_by = Column(String(200), default='')
    message = Column(String(500), default='')  # 수정 메모
    text = Column(Text, default='')  # 이 판의 본문 (다음 판과 비교할 때)
    diff = Column(Text, default='')
    summary = Column(Text, default='')
    summary_status = Column(String(10), default='')  # '' 아직 / done / failed / none(LLM 없음)
    tries = Column(Integer, default=0)  # 본문 읽기·요약 재시도 횟수 (confluence_watch.retry_failed_updates)
    retried_at = Column(DateTime)
    seen = Column(Boolean, default=False, index=True)
    created_at = Column(DateTime, default=_now)


class TaskLink(Base):
    __tablename__ = 'task_links'
    __table_args__ = (UniqueConstraint('src_id', 'dst_id', name='uq_task_link'),)

    id = Column(Integer, primary_key=True)
    src_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), nullable=False, index=True)
    dst_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), nullable=False, index=True)
    relation = Column(String(20), nullable=False, default='관련')
    note = Column(Text, default='')
    created_at = Column(DateTime, default=_now)


class Person(Base):
    """임원. aliases 는 원문에서 이 사람을 부르는 다른 이름들(쉼표 구분, 예: '김부사장, 김 부사장, CTO').
    이름이나 별칭이 원문에 나오면 그 이력이 이 사람에게 자동으로 연결된다."""
    __tablename__ = 'people'

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    position = Column(String(100), default='')  # 직위
    org = Column(String(200), default='')  # 소속
    aliases = Column(String(500), default='')
    note = Column(Text, default='')
    active = Column(Boolean, nullable=False, default=True)  # 퇴임 등으로 더 이상 추적하지 않으면 False
    # People in SAIT(researchers 테이블)에서 불러온 임원이면 그 사번(researcher_id). 직접 등록한 임원은 ''
    source_id = Column(String(50), default='', index=True)
    synced_at = Column(DateTime, nullable=True)  # 마지막으로 People in SAIT 정보로 갱신한 시각
    # People in SAIT 인사 정보 (불러오기 때 비어 있으면 채우고, 다르면 덮어쓸지 제안). 나이·연차·근속은 화면에서 계산
    employment_status = Column(String(50), default='')  # 재직상태 (재직/휴직 등)
    birth_year = Column(String(10), default='')
    hire_date = Column(String(10), default='')  # 입사일(그룹입사일) YYYY-MM-DD
    promotion_date = Column(String(10), default='')  # 승격 기준일 — 연차 계산용
    education = Column(String(300), default='')  # 최종학력 '박)○○대학교 전공'
    # 'current' = 최근 불러오기 때 People in SAIT 현재 임원, 'former' = 퇴직·전출 등으로 빠진(과거) 임원,
    # '' = 직접 등록(사번 없음) — 임원 목록 기본 화면은 current 와 직접 등록한 추적 중 임원만 보인다
    hr_state = Column(String(10), default='')
    # 불러오기에서 덮어쓰지 않고 유지하기로 한 People in SAIT 값 (JSON {필드: 그때의 값}) — 다음 제안에서 기본 해제
    sync_skip = Column(Text, default='')
    # '' = 임원, 'leader' = 리더급(조직 직책자 — services/leader_sync.py, /leaders). 같은 화면(/people/<id>)·기록·경력·평가를 쓴다
    role = Column(String(10), default='', index=True)
    assignment = Column(String(200), default='')  # 직책 (팀장·그룹장 등 — 여러 조직을 맡으면 쉼표)
    org_path = Column(String(300), default='')  # 상위 조직까지 (1단계 > 2단계 > 3단계)
    # 리더급 현황 칸(services/leaders.py STATUS_COLUMNS) — leader_info: 불러온 값(JSON), leader_manual: 화면에서 고친 값(JSON,
    # 불러오기를 다시 해도 유지 — 불러온 값보다 앞선다). 임원도 리더급 현황에 나오면 같은 칸을 쓴다
    leader_info = Column(Text, default='')
    leader_manual = Column(Text, default='')
    # 리더를 직접 임원으로 올린 날 (YYYY-MM-DD) — People in SAIT 임원 목록에 아직 없어도 임원으로 두고(퇴직 처리·리더로
    # 되돌리기 안 함) 직책구분은 임원/Master. People in SAIT 에 임원으로 나오면 비운다
    exec_manual = Column(String(10), default='')
    # 화면에서 직접 정한 재직상태 (재직·휴직·퇴직·전출) — People in SAIT 에 아직 반영되지 않았어도 지금 상태로.
    # 불러오기가 이 값을 덮지 않고, 퇴직·전출은 People in SAIT 임원 목록에서도 빠지면 비운다
    status_manual = Column(String(10), default='')
    status_manual_at = Column(String(10), default='')
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class LeaderSnapshot(Base):
    """리더급 현황 버전 — 유효일마다 현황 표 전체를 그대로 남긴다 (services/leader_versions.py).
    같은 유효일로 다시 저장하면 그 버전을 바꾼다."""
    __tablename__ = 'leader_snapshots'

    id = Column(Integer, primary_key=True)
    valid_date = Column(String(10), nullable=False, unique=True, index=True)  # 유효일 YYYY-MM-DD
    rows = Column(Text, default='')  # JSON [{현황 칸..., 'person_id', 'role'}]
    columns = Column(Text, default='')  # JSON [칸 이름] — 이 기준일에 보이는 칸 (비면 기본 칸). 숨긴 칸 값도 rows 에 남는다
    note = Column(String(300), default='')  # 'SAIT 불러오기' · '엑셀 업로드' · 직접 적은 메모
    saved_by = Column(String(100), default='')
    saved_at = Column(DateTime, default=_now)


class LeaderTerm(Base):
    """리더급 기간 — 보직(조직장: 조직과 연동) 또는 직책(임원/Master·R.Master 등) 하나를 맡은 기간 (services/leader_terms.py).
    기준일 명단 = 그날 걸친 기간이 있는 사람. 과제구분·과제명처럼 손으로 넣는 칸은 기간마다(values)."""
    __tablename__ = 'leader_terms'

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    kind = Column(String(10), nullable=False, default='보직')  # '보직' | '직책'
    title = Column(String(100), default='')  # 보직: 직책명(플랫폼장·그룹장·PL·PM·파트장…) / 직책: 임원/Master·R.Master…
    dep_id = Column(String(50), default='')  # 보직: People in SAIT 조직 id (team_refer.dep_id)
    org = Column(String(200), default='')  # 보직: 맡은 조직 이름
    org_levels = Column(Text, default='')  # 보직: JSON {"1": Platform, "2": 그룹, "3": 과제/파트} — 그때 조직 경로
    layer = Column(Integer, default=0)  # 보직: 맡은 조직 단계 (1 플랫폼/팀 · 2 그룹 · 3 파트)
    start = Column(String(10), default='')  # YYYY-MM-DD
    end = Column(String(10), default='')  # YYYY-MM-DD (그날까지 맡음) — 비면 지금도
    source = Column(String(10), default='manual')  # 'sait' 불러옴 | 'manual' 직접
    edited = Column(Boolean, nullable=False, default=False)  # 불러온 기간을 사람이 고침 → 다시 불러와도 그대로
    values = Column(Text, default='')  # JSON {칸: 값} — 이 기간에 손으로 넣은 칸 (과제구분·과제명·더한 칸…)
    note = Column(String(300), default='')
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class LeaderOrgOrder(Base):
    """조직 건제 순 열쇠 — People in SAIT 팀/리더 참조의 지금 조직코드(dep_code)로, 불러올 때마다 통째로 바꾼다
    (Researcher-board 가 저장할 때마다 조직코드를 1~N 으로 다시 매기므로 기간에 열쇠를 남겨 두지 않고 그릴 때 찾는다).
    key: 'dep:<dep_id>' · 'name:<조직 이름>' · 'sid:<사번>'(그 사람 소속 조직), order: JSON [숫자, 조직코드, 깊이, 이름]."""
    __tablename__ = 'leader_org_order'

    key = Column(String(250), primary_key=True)
    order = Column(Text, default='')


class HistoryTask(Base):
    """한 이력이 여러 업무에 걸칠 때 — 이력의 업무(history.task_id) 말고 함께 걸친 다른 업무들.
    걸친 업무마다 그 업무의 이력 목록에 같이 보인다."""
    __tablename__ = 'history_tasks'

    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), primary_key=True)
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True, index=True)


class HistoryReference(Base):
    """이력이 다룬 참고자료 — 참고자료 탭에서 '이 자료에 대한 기록'을 남길 때. 자료 하나에 기록이 여럿일 수 있다
    (자료가 처음 붙은 이력은 references_.history_id)."""
    __tablename__ = 'history_references'

    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), primary_key=True)
    reference_id = Column(Integer, ForeignKey('references_.id', ondelete='CASCADE'), primary_key=True, index=True)


class HistoryPerson(Base):
    __tablename__ = 'history_people'

    history_id = Column(Integer, ForeignKey('history.id', ondelete='CASCADE'), primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), primary_key=True, index=True)


class PersonCareer(Base):
    """임원 경력 이력 — People in SAIT 의 월별 인원 스냅샷(researchers_history)에서 직급·소속이 바뀐 시점과
    인사발령(hr_orders)을 불러올 때마다 쌓는다. 원천에서 사라져도 지우지 않는다(누적).
    source_key 로 같은 항목을 두 번 넣지 않는다 (snap:YYYY-MM / order:날짜:발령명:부서)."""
    __tablename__ = 'person_career'
    __table_args__ = (UniqueConstraint('person_id', 'source_key', name='uq_person_career_key'),)

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    kind = Column(String(20), nullable=False)  # '직급·소속' | '발령'
    date = Column(String(10), nullable=False, default='')  # YYYY-MM 또는 YYYY-MM-DD
    position = Column(String(100), default='')
    org = Column(String(200), default='')
    title = Column(String(200), default='')  # 발령명
    assignment = Column(String(100), default='')  # 직책
    source_key = Column(String(300), nullable=False)
    created_at = Column(DateTime, default=_now)


class PersonHighlight(Base):
    """임원 주요 이력 — 발령이력·경력 이력을 사람이(또는 AI 초안을 고쳐) 정리한 핵심 경력 한 줄씩.
    source: manual(직접 입력·수정) / ai(AI 초안 그대로) / rule(규칙 초안) / excel(엑셀 일괄 업로드)."""
    __tablename__ = 'person_highlights'

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    date = Column(String(10), default='')  # YYYY / YYYY.MM / YYYY.MM.DD
    text = Column(String(500), nullable=False)
    sort = Column(Integer, default=0)
    source = Column(String(20), default='manual')
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class PersonEvaluation(Base):
    """임원 평가 이력 — 해마다 임원종합평가·MBO 등. 종류(kind)는 자유 문자열이라 엑셀에서 새 평가가 오면 그대로 생긴다."""
    __tablename__ = 'person_evaluations'
    __table_args__ = (UniqueConstraint('person_id', 'year', 'kind', name='uq_person_eval'),)

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    year = Column(Integer, nullable=False)
    kind = Column(String(50), nullable=False)
    grade = Column(String(50), default='')
    note = Column(Text, default='')
    source = Column(String(20), default='manual')
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class ExecExclusion(Base):
    """지운 임원의 사번 — People in SAIT 임원 불러오기(services/people_sync.py)가 다시 추가하자고 하지 않는다.
    같은 사번으로 임원을 직접 추가하면 풀린다."""
    __tablename__ = 'exec_exclusions'

    source_id = Column(String(50), primary_key=True)
    name = Column(String(100), default='')
    excluded_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class LeaderExclusion(Base):
    """리더 명단에서 지운 사번 — 다음 리더 불러오기(services/leader_sync.py)에서 다시 추가하지 않는다.
    같은 사번을 '직접 추가'하면 풀린다."""
    __tablename__ = 'leader_exclusions'

    source_id = Column(String(50), primary_key=True)
    name = Column(String(100), default='')
    excluded_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class PersonLeadership(Base):
    """리더십진단 — People in SAIT leadership 표(연도·평가자 그룹별 역량 점수)를 리더 불러오기 때 옮겨 둔다.
    scores: JSON {역량: 점수} (미래통찰·성과창출·몰입촉진·인재육성·자기관리·저해행동)."""
    __tablename__ = 'person_leadership'
    __table_args__ = (UniqueConstraint('person_id', 'year', 'evaluator_group', name='uq_person_leadership'),)

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    year = Column(Integer, nullable=False)
    evaluator_group = Column(String(30), nullable=False, default='')  # 본인 / 동료 / 상사 / 부서원 / 타인평균
    scores = Column(Text, default='')
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class PersonAttribute(Base):
    """임원 추가 항목 — 엑셀 업로드에서 기존 칸과 맞지 않는 제목이 오면 이 이름으로 새 항목을 만들어 담는다."""
    __tablename__ = 'person_attributes'
    __table_args__ = (UniqueConstraint('person_id', 'name', name='uq_person_attr'),)

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    value = Column(Text, default='')
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Schedule(Base):
    """원장님·피플팀장 일정 — 비서실 메일을 AI 가 정리해 넣거나 직접 입력. 지난 일정이 곧 일정 이력이다.
    날짜만 있고 시간이 없으면 종일 일정(start_time=''). owner: 누구 일정인지 (services/schedules.py OWNERS)."""
    __tablename__ = 'schedules'

    id = Column(Integer, primary_key=True)
    owner = Column(String(20), default='director', index=True)
    date = Column(String(10), nullable=False, index=True)  # YYYY-MM-DD (여러 날 일정이면 첫날)
    end_date = Column(String(10), default='', index=True)  # 여러 날에 걸친 일정(휴가·출장)의 마지막 날 ('' = 하루)
    start_time = Column(String(5), default='')  # HH:MM ('' = 종일·시간 미정)
    end_time = Column(String(5), default='')
    title = Column(String(300), nullable=False)
    location = Column(String(300), default='')
    attendees = Column(Text, default='')
    category = Column(String(30), default='')  # 회의/보고/행사/외부/출장/면담/기타
    details = Column(Text, default='')  # 세부 사항·결과
    source = Column(String(20), default='manual')  # manual / mail
    import_id = Column(Integer, ForeignKey('schedule_imports.id', ondelete='SET NULL'), nullable=True)
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Absence(Base):
    """임원 부재 — 휴가·출장·교육 등으로 자리를 비우는 기간. 한 사람당 한 건(여럿이 같이 가는 출장은 사람마다)."""
    __tablename__ = 'absences'

    id = Column(Integer, primary_key=True)
    person_id = Column(Integer, ForeignKey('people.id', ondelete='CASCADE'), nullable=False, index=True)
    kind = Column(String(20), default='휴가')
    start_date = Column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    end_date = Column(String(10), nullable=False, index=True)
    time_range = Column(String(50), default='')  # 부재 시간대 (선택) '09:00~12:00' · '오후' — 비면 종일
    place = Column(String(300), default='')  # 행선지
    content = Column(Text, default='')  # 일정 내용
    note = Column(Text, default='')  # 메모
    # 예전 칸 — 더는 쓰지 않는다(반차는 시간대로, 대결자는 메모로 옮김: _migrate_absences)
    half = Column(String(10), default='')
    deputy = Column(String(100), default='')
    source_mail_id = Column(Integer, nullable=True, index=True)  # 메일에서 뽑아 등록했으면 그 메일 (inbound_mails.id)
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class ScheduleImport(Base):
    """일정 메일 한 통(붙여넣기·파일) — 원문을 그대로 두고 AI 가 일정 목록으로 정리한 결과를 담는다.
    사람이 확인하고 반영(applied)해야 schedules 에 들어간다."""
    __tablename__ = 'schedule_imports'

    id = Column(Integer, primary_key=True)
    owner = Column(String(20), default='director')  # 누구 일정 메일인지 — 반영하면 그 사람 일정으로 들어간다
    name = Column(String(300), default='')  # 메일 제목 또는 파일 이름
    mail_date = Column(String(10), default='')  # 메일 보낸 날 (상대 날짜 '다음주 월요일' 해석 기준)
    raw_text = Column(Text, default='')
    status = Column(String(20), default='pending')  # pending / done / failed
    events = Column(Text, default='')  # JSON 목록
    error = Column(Text, default='')
    applied_at = Column(DateTime, nullable=True)
    # 사람이 일정 표를 고친(또는 고친 표로 반영한) 시각 — 있으면 다시 열 때 고친 값을 그대로 보여 준다
    edited_at = Column(DateTime, nullable=True)
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class InboundMail(Base):
    """POP3 로 받아 온 메일 한 통 — 규칙에 맞으면 자동 반영, 아니면 AI 추천을 사람이 확인한다.
    uidl(POP3 고유 번호)로 같은 메일을 두 번 가져오지 않는다."""
    __tablename__ = 'inbound_mails'

    id = Column(Integer, primary_key=True)
    uidl = Column(String(200), nullable=False, unique=True)
    message_id = Column(String(300), default='')
    # 메일 스레드 (services/mail_threads.py) — 머리글은 <id> 들을 소문자로 띄어 써서
    in_reply_to = Column(String(1000), default='')
    references_hdr = Column(Text, default='')
    thread_key = Column(String(300), default='', index=True)
    # 정기 메일 모음 (services/mail_series.py) — 주간보고처럼 주기적으로 오는 메일을 한곳에 쌓아 본다
    series_id = Column(Integer, ForeignKey('mail_series.id', ondelete='SET NULL'), nullable=True, index=True)
    subject = Column(String(500), default='')
    sender = Column(String(300), default='')
    mail_date = Column(String(10), default='')
    mail_at = Column(DateTime, nullable=True)  # 메일을 보낸(받은) 시각 — Date 머리, 서버 시간대 (예전 메일은 없음)
    body = Column(Text, default='')
    # HTML 원문 (스크립트·스타일 뺀 것) — 본문 글을 만드는 방식이 나아지면 여기서 다시 만들고, 원문 모양으로 보여 준다.
    # 예전 메일은 비어 있다 (받은 메일 화면의 '원문 다시 읽기'로 채운다)
    body_html = Column(Text, default='')
    body_ver = Column(Integer, default=0)  # body 를 만든 mail_text.TEXT_VERSION
    # skipped(오래돼 건너뜀) / auto(규칙으로 자동 반영) / review(확인 필요) / done(사람이 반영) / ignored(무시) / failed
    status = Column(String(20), default='review', index=True)
    kind = Column(String(20), default='')  # schedule / task / both / ignore — 규칙 또는 AI 판단
    rule_id = Column(Integer, ForeignKey('mail_rules.id', ondelete='SET NULL'), nullable=True)
    reason = Column(String(500), default='')  # 분류 근거 (규칙 이름 또는 AI 설명)
    suggestion = Column(Text, default='')  # JSON — AI 가 뽑은 업무 후보 등
    schedule_import_id = Column(Integer, ForeignKey('schedule_imports.id', ondelete='SET NULL'), nullable=True)
    task_ids = Column(String(500), default='')  # 만든 업무 id (쉼표)
    category_id = Column(Integer, ForeignKey('mail_categories.id', ondelete='SET NULL'), nullable=True, index=True)
    category_source = Column(String(10), default='')  # '' 아직 / ai / kind(LLM 없이 종류로) / manual(사람이 고름)
    error = Column(Text, default='')
    received_at = Column(DateTime, default=_now)
    handled_at = Column(DateTime, nullable=True)
    handled_by = Column(String(100), default='')
    # 규칙·정기 메일 모음이 사람 확인 없이 처리(자동 처리·무시·처리 완료)했고 아직 사람이 맞는지 보지 않음 —
    # 받은 메일 '확인 필요' 목록에 함께 보인다 (잘못 분류된 메일을 놓치지 않게). 이 칸이 생기기 전 메일은 False.
    auto_check = Column(Boolean, default=False, index=True)


class MailAttachment(Base):
    """받은 메일의 첨부 파일. doc_key = 파일 이름에서 날짜·_r1·_v2·최종 같은 꼬리표를 뗀 '같은 문서' 열쇠
    (services/doc_versions.py) — 같은 열쇠끼리 메일 날짜 순으로 판(버전)을 매긴다."""
    __tablename__ = 'mail_attachments'

    id = Column(Integer, primary_key=True)
    mail_id = Column(Integer, ForeignKey('inbound_mails.id', ondelete='CASCADE'), nullable=False, index=True)
    filename = Column(String(300), nullable=False)
    file_path = Column(String(500), default='')  # UPLOAD_DIR 기준
    size = Column(Integer, default=0)
    sha256 = Column(String(64), default='', index=True)
    doc_key = Column(String(300), default='', index=True)
    created_at = Column(DateTime, default=_now)
    # 내용 읽기·AI 요약 (services/doc_text.py, services/doc_summary.py) — text_at 이 비어 있으면 아직 안 읽음
    text = Column(Text, default='')
    text_note = Column(String(300), default='')  # 글자를 못 뽑은 이유
    text_at = Column(DateTime)
    doc_type = Column(String(50), default='')
    summary = Column(Text, default='')
    sections = Column(Text, default='')  # 문서 종류별 요약 형식의 칸 — JSON [{name, text}]
    tags = Column(String(500), default='')  # 쉼표로
    key_dates = Column(Text, default='')  # JSON [{'date','what'}]
    changes = Column(Text, default='')  # 앞 판과 달라진 점
    analyzed_at = Column(DateTime)
    excluded = Column(Boolean, default=False)  # 참고자료 판 이력에서 뺌 (메일·파일은 그대로)


class MorningDigestConfig(Base):
    __tablename__ = 'morning_digest_config'
    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    recipients = Column(Text, default='')
    send_time = Column(String(5), default='07:00')
    timezone = Column(String(100), default='Asia/Seoul')
    weekdays_only = Column(Boolean, default=False)
    app_url = Column(String(1000), default='')
    updated_by = Column(String(100), default='')
    # 이 날(설정 시간대의 YYYY-MM-DD)부터 발송. 발송 시각이 지난 뒤 켜거나 시각을 바꾸면 다음 날부터.
    active_from = Column(String(10), default='')
    # 맨 위에 AI 가 정리한 진행 상황을 넣을지 — 비어 있으면(NULL, 예전 설정) 켜진 것으로 본다. 0 끔 / 1 켬
    ai_summary = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class MorningDigestDelivery(Base):
    __tablename__ = 'morning_digest_deliveries'
    day = Column(String(10), primary_key=True)  # 발송일
    status = Column(String(20), nullable=False, default='preparing')
    recipients = Column(Text, default='')
    timezone = Column(String(100), default='Asia/Seoul')
    started_at = Column(DateTime, default=_now)
    finished_at = Column(DateTime)
    outbound_id = Column(Integer, nullable=True)
    error = Column(Text, default='')


class OutboundMail(Base):
    """이 시스템에서 보낸 메일 기록 (services/outbox.py). related_kind/id: 무엇을 보냈나 — task / schedule /
    absence / mail(회신) 과 그 id(일정·부재는 기간 'YYYY-MM-DD~YYYY-MM-DD')."""
    __tablename__ = 'outbound_mails'

    id = Column(Integer, primary_key=True)
    to_addrs = Column(Text, default='')  # 쉼표
    cc_addrs = Column(Text, default='')
    subject = Column(String(500), default='')
    body_html = Column(Text, default='')
    attachments = Column(Text, default='')  # 첨부 파일 이름 (쉼표)
    status = Column(String(10), default='sent')  # sent / failed
    error = Column(Text, default='')
    related_kind = Column(String(20), default='', index=True)
    related_id = Column(String(50), default='', index=True)
    sent_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class MailSeries(Base):
    """정기 메일 모음 — 보낸 사람·제목에 글자가 들어 있는 메일(회신 제외)을 한 모음으로 쌓는다.
    file_away 면 모음에 들어온 새 메일은 AI 처리 없이 '처리 완료'로 (확인 필요에 쌓이지 않게)."""
    __tablename__ = 'mail_series'

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    sender_pattern = Column(String(300), default='')
    subject_pattern = Column(String(300), default='')
    file_away = Column(Boolean, nullable=False, default=True)
    # 회신·전달(RE:/FW:)도 모으기 — 제목만 맞으면(보낸 사람 조건 무시) 모으고, 처리 완료로 두지 않는다
    include_replies = Column(Boolean, nullable=False, default=False)
    # 이 모음의 메일을 자동으로 연결할 업무 (보통 '추적' 업무 — services/tracking.py)
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='SET NULL'), nullable=True, index=True)
    excluded = Column(Text, default='')  # 사람이 '모음에서 빼기' 한 메일 id (쉼표) — 다시 모을 때도 넣지 않는다
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class MailCategory(Base):
    """받은 메일 1차 분류 (services/mail_categories.py) — 이름과 설명(AI 가 고를 때 참고)을 화면에서 관리한다."""
    __tablename__ = 'mail_categories'

    id = Column(Integer, primary_key=True)
    name = Column(String(50), nullable=False, unique=True)
    description = Column(String(500), default='')
    action = Column(String(20), default='')  # 이 분류면 할 AI 처리 — schedule / schedule_people / absence / task / ''
    sort = Column(Integer, default=0)
    created_at = Column(DateTime, default=_now)


class SummaryFormat(Base):
    """AI 요약 형식 (services/summary_formats.py) — 기록 유형·문서 종류마다 AI 가 채울 칸(이름·무엇을 쓰는지)."""
    __tablename__ = 'summary_formats'
    __table_args__ = (UniqueConstraint('target', 'kind', name='uq_summary_format'),)

    id = Column(Integer, primary_key=True)
    target = Column(String(20), nullable=False)  # history(기록 유형별) / document(문서 종류별)
    kind = Column(String(50), nullable=False)  # 기록 유형('회의') 또는 문서 종류('회의록')
    sections = Column(Text, default='')  # JSON [{name, hint}]
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class MailRule(Base):
    """받은 메일 분류 규칙 — 보낸 사람/제목/본문에 글자가 들어 있으면 그 동작. auto 면 확인 없이 바로 반영."""
    __tablename__ = 'mail_rules'

    id = Column(Integer, primary_key=True)
    name = Column(String(100), default='')
    field = Column(String(20), default='sender')  # sender / subject / body
    pattern = Column(String(300), nullable=False)
    action = Column(String(20), default='task')  # schedule / task / ignore
    auto = Column(Boolean, nullable=False, default=False)
    parent_task_id = Column(Integer, ForeignKey('tasks.id', ondelete='SET NULL'), nullable=True)  # 업무를 이 아래에
    category_id = Column(Integer, ForeignKey('mail_categories.id', ondelete='SET NULL'), nullable=True)  # 이 분류로
    sort = Column(Integer, default=0)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=_now)


class DocKeyAlias(Base):
    """사용자가 합친 문서 — 파일 이름에서 나온 열쇠(key)를 다른 문서의 열쇠(target)로 본다 (services/documents.py
    merge/split). 앞으로 같은 이름 규칙의 파일이 와도 합친 문서로 들어간다."""
    __tablename__ = 'doc_key_aliases'

    id = Column(Integer, primary_key=True)
    key = Column(String(300), nullable=False, unique=True)
    target = Column(String(300), nullable=False)
    created_at = Column(DateTime, default=_now)


class Embedding(Base):
    """의미 검색용 벡터 (services/embed.py) — 이력·메일 첨부·참고자료마다 하나. 만든 글의 sha256 으로 바뀐 것을 안다."""
    __tablename__ = 'embeddings'
    __table_args__ = (UniqueConstraint('kind', 'item_id', name='uq_embedding_item'),)

    id = Column(Integer, primary_key=True)
    kind = Column(String(10), nullable=False)  # history / mail / ref
    item_id = Column(Integer, nullable=False)
    model = Column(String(100), default='')
    text_hash = Column(String(64), default='')
    dim = Column(Integer, nullable=True)
    vector = Column(LargeBinary, nullable=False)  # float32 단위 벡터
    updated_at = Column(DateTime, default=_now)


class EmbeddingPassage(Base):
    """원문 전체의 겹치는 구간들. 상위 embeddings 행 교체와 함께 원자적으로 갱신한다."""
    __tablename__ = 'embedding_passages'
    __table_args__ = (UniqueConstraint('embedding_id', 'position', name='uq_embedding_passage'),)

    id = Column(Integer, primary_key=True)
    embedding_id = Column(Integer, ForeignKey('embeddings.id', ondelete='CASCADE'), nullable=False, index=True)
    position = Column(Integer, nullable=False)
    start_offset = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    context = Column(String(1000), default='')
    vector = Column(LargeBinary, nullable=False)


class SearchIndexIssue(Base):
    """자동 검색 준비 실패. 재시작·여러 웹 워커 사이에서도 사유와 재시도 상태를 유지한다."""
    __tablename__ = 'search_index_issues'
    __table_args__ = (UniqueConstraint('kind', 'item_id', name='uq_search_index_issue'),)

    id = Column(Integer, primary_key=True)
    kind = Column(String(10), nullable=False)  # mail / ref / server
    item_id = Column(Integer, nullable=False)
    title = Column(String(300), default='')
    error = Column(Text, default='')
    attempts = Column(Integer, default=0)
    retry_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=_now)


class MaterialIdentity(Base):
    """파일 이름 규칙이 바뀌어도 자료 링크·모음 소속을 유지하는 고유 ID."""
    __tablename__ = 'material_identities'
    __table_args__ = (UniqueConstraint('kind', 'source_key', name='uq_material_source'),)
    id = Column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    kind = Column(String(10), nullable=False)  # doc / ref / inbox / history
    source_key = Column(String(300), nullable=False)
    redirect_to = Column(String(32), ForeignKey('material_identities.id'), nullable=True)
    created_at = Column(DateTime, default=_now)


class MaterialCollection(Base):
    __tablename__ = 'material_collections'
    id = Column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    name = Column(String(100), nullable=False)
    description = Column(Text, default='')
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class MaterialMembership(Base):
    __tablename__ = 'material_memberships'
    collection_id = Column(String(32), ForeignKey('material_collections.id', ondelete='CASCADE'), primary_key=True)
    material_id = Column(String(32), ForeignKey('material_identities.id', ondelete='CASCADE'), primary_key=True)
    state = Column(String(12), nullable=False, default='accepted')  # accepted / suggested / rejected
    source = Column(String(12), default='manual')
    reason = Column(String(500), default='')
    updated_by = Column(String(100), default='')
    updated_at = Column(DateTime, default=_now)


class RetrievalFeedback(Base):
    __tablename__ = 'retrieval_feedback'
    id = Column(Integer, primary_key=True)
    query = Column(String(1000), nullable=False)
    scope = Column(String(100), default='all')
    source_ids = Column(Text, default='[]')
    useful = Column(Boolean, nullable=False)
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class GlossaryTerm(Base):
    """사내 용어집 (services/glossary.py) — 사람이 아닌 것(조직·과제·회의·약어 등)의 대표 용어와 같은 말.
    검색할 때 같은 말로도 찾고, AI 에게 원문에 나온 용어의 뜻을 알려 주고, AI 태그를 대표 용어로 맞춘다.
    사람은 임원 별칭(people.aliases)이 맡는다."""
    __tablename__ = 'glossary_terms'

    id = Column(Integer, primary_key=True)
    term = Column(String(100), nullable=False, unique=True)
    synonyms = Column(String(1000), default='')  # 쉼표 구분
    category = Column(String(20), default='')
    description = Column(Text, default='')
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class DocExclusion(Base):
    """참고자료 판 이력에서 뺀 문서 (services/documents.py exclude) — 이 열쇠의 파일은 앞으로 오는 것도 이력에서 뺀다."""
    __tablename__ = 'doc_exclusions'

    id = Column(Integer, primary_key=True)
    key = Column(String(300), nullable=False, unique=True)
    label = Column(String(300), default='')  # 뺄 때의 문서 이름 (되돌리기 목록)
    created_by = Column(String(100), default='')
    created_at = Column(DateTime, default=_now)


class DocumentCache(Base):
    """참고자료 문서 목록 미리 만들어 두기 (services/documents.py refresh_cache) — 문서마다 판 이력을 JSON 으로,
    검색할 글(파일 이름·요약·태그·메일 제목·본문 앞부분)과 함께. key '' 줄은 만들 때의 원본 상태(stamp)."""
    __tablename__ = 'document_cache'

    key = Column(String(300), primary_key=True)
    data = Column(Text, default='')
    search_text = Column(Text, default='')
    updated = Column(String(10), default='')  # 가장 최근 판 날짜 (정렬)
    latest_at = Column(String(20), default='')  # 가장 최근 판의 받은·올린 시각 (정렬)
    has_mail = Column(Boolean, default=False)
    refreshed_at = Column(DateTime, default=_now)


class TaskSummary(Base):
    """업무 AI 요약 (services/task_summary.py) — 하위 업무·이력·참고자료를 묶어 쉬는 시간에 미리 만든다.
    source_hash 는 요약에 넣은 글의 sha256 — 같으면 다시 묻지 않는다."""
    __tablename__ = 'task_summaries'

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), nullable=False, unique=True)
    data = Column(Text, default='')  # JSON {'overview', 'progress', 'next', 'references'}
    source_hash = Column(String(64), default='')
    generated_at = Column(DateTime, nullable=True)
    error = Column(Text, default='')


class Todo(Base):
    """예전 '할 일' — 지금은 업무(하위 업무)로 합쳐졌다. 예전 DB 에 남은 행은 시작할 때 업무로 옮기고 지운다
    (_merge_todos_into_tasks). 새로 쓰지 않는다."""
    __tablename__ = 'todos'

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, ForeignKey('tasks.id', ondelete='CASCADE'), nullable=True, index=True)
    title = Column(String(500), nullable=False)
    due_date = Column(String(10), default='')  # YYYY-MM-DD, 비우면 날짜 없음
    done = Column(Boolean, nullable=False, default=False)
    done_at = Column(DateTime, nullable=True)
    assignee_id = Column(String(100), default='')  # 사용자 DB 의 user_id
    assignee_name = Column(String(100), default='')
    created_by = Column(String(100), default='')
    source_history_id = Column(Integer, ForeignKey('history.id', ondelete='SET NULL'), nullable=True)
    created_at = Column(DateTime, default=_now)


def make_engine(url: str | None = None):
    url = url or os.environ.get('EXEC_ORG_DATABASE_URL', '').strip()
    if not url:
        os.makedirs(DATA_DIR, exist_ok=True)
        url = 'sqlite:///' + os.path.join(DATA_DIR, 'exec_org.db')
    if url.startswith('sqlite'):
        # gunicorn 워커 여러 개 + AI 정리 스레드가 같은 파일에 쓰므로 잠금을 기다리게 한다
        engine = create_engine(url, future=True, connect_args={'timeout': 30})

        @event.listens_for(engine, 'connect')
        def _sqlite_pragmas(dbapi_conn, _):
            dbapi_conn.execute('PRAGMA foreign_keys=ON')  # ON DELETE CASCADE 가 기본 꺼져 있다
            dbapi_conn.execute('PRAGMA journal_mode=WAL')  # 읽기가 쓰기를 막지 않게
    else:
        engine = create_engine(url, future=True, pool_pre_ping=True)
    # 워커들이 동시에 떠서 같은 테이블을 동시에 만들려다 한쪽이 실패할 수 있어 몇 번 재시도한다
    for attempt in range(5):
        try:
            existing = set(inspect(engine).get_table_names())
            Base.metadata.create_all(engine)
            if 'mail_categories' not in existing:
                _seed_mail_categories(engine)
            if 'summary_formats' not in existing:
                _seed_summary_formats(engine)
            _add_missing_columns(engine)
            _upgrade_mail_categories(engine)
            _relax_not_null(engine)
            _merge_todos_into_tasks(engine)
            _backfill_assignees(engine)
            _link_source_history(engine)
            _migrate_absences(engine)
            _default_schedule_owner(engine)
            _pad_short_source_ids(engine)
            break
        except Exception:  # noqa: BLE001
            if attempt == 4:
                raise
            time.sleep(0.5 * (attempt + 1))
    return engine


def _seed_mail_categories(engine):
    """메일 분류 표를 처음 만들 때 기본 분류를 넣는다 (그 뒤로는 화면에서 고친 대로)."""
    from services.mail_category_defaults import DEFAULTS
    with engine.begin() as conn:
        if conn.execute(text('SELECT COUNT(*) FROM mail_categories')).scalar():
            return
        for i, (name, desc, action) in enumerate(DEFAULTS):
            try:
                with conn.begin_nested():
                    conn.execute(text('INSERT INTO mail_categories (name, description, action, sort, created_at) '
                                      'VALUES (:n, :d, :a, :s, CURRENT_TIMESTAMP)'),
                                 {'n': name, 'd': desc, 'a': action, 's': i})
            except Exception:  # noqa: BLE001 — 다른 워커가 먼저 넣었으면 그대로
                pass


def _upgrade_mail_categories(engine):
    """예전 기본 분류(일정·업무 요청·임원 동향·보고·자료·공지·안내·기타, 처리 없음)를 처리와 묶인 새 기본 분류로
    (원장님 일정·피플팀장 일정·임원 부재·업무 이력·기타). 처리가 정해진 분류가 하나라도 있으면 이미 바꾼 것 — 그대로."""
    from services.mail_category_defaults import upgrade_defaults
    from sqlalchemy.orm import Session
    with Session(engine) as s:
        if upgrade_defaults(s, MailCategory, InboundMail):
            s.commit()


def _seed_summary_formats(engine):
    """요약 형식 표를 처음 만들 때 기본 형식을 넣는다 (그 뒤로는 화면에서 고친 대로)."""
    import json
    from services.summary_format_defaults import DEFAULTS
    with engine.begin() as conn:
        if conn.execute(text('SELECT COUNT(*) FROM summary_formats')).scalar():
            return
        for target, kind, sections in DEFAULTS:
            try:
                with conn.begin_nested():
                    conn.execute(text('INSERT INTO summary_formats (target, kind, sections, updated_at) '
                                      'VALUES (:t, :k, :s, CURRENT_TIMESTAMP)'),
                                 {'t': target, 'k': kind, 's': json.dumps(
                                     [{'name': n, 'hint': h} for n, h in sections], ensure_ascii=False)})
            except Exception:  # noqa: BLE001 — 다른 워커가 먼저 넣었으면 그대로
                pass


def _add_missing_columns(engine):
    """create_all 은 이미 있는 테이블에 새 컬럼을 추가하지 않는다 — 이전 버전으로
    만든 DB 에 나중에 추가된 컬럼(예: history.summary)을 ALTER TABLE 로 붙인다."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {c['name'] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                coltype = col.type.compile(dialect=engine.dialect)
                if isinstance(col.type, (String, Text)):
                    default = " DEFAULT ''"
                elif isinstance(col.type, Boolean):
                    default = ' DEFAULT FALSE'
                else:
                    default = ''
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {coltype}{default}'))
                if col.index:  # 나중에 붙인 칸의 색인도 (create_all 과 같은 이름)
                    conn.execute(text(f'CREATE INDEX IF NOT EXISTS ix_{table.name}_{col.name} '
                                      f'ON {table.name} ({col.name})'))



def _pad_short_source_ids(engine):
    """엑셀 업로드가 앞자리 0 을 지운 채 넣은 사번(숫자 8자리 미만)을 8자리로 — 같은 사번이 이미 있으면 그대로 둔다."""
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT id, source_id FROM people WHERE source_id IS NOT NULL AND source_id != ''")).all()
        have = {sid for _, sid in rows}
        for pid, sid in rows:
            s = (sid or '').strip()
            if s.isdigit() and len(s) < 8 and s.zfill(8) not in have:
                conn.execute(text('UPDATE people SET source_id = :s WHERE id = :i'), {'s': s.zfill(8), 'i': pid})
                have.add(s.zfill(8))


def _default_schedule_owner(engine):
    """일정 주인(owner) 칸이 생기기 전의 일정·가져오기는 모두 원장님 일정이다."""
    with engine.begin() as conn:
        for table in ('schedules', 'schedule_imports'):
            conn.execute(text(f"UPDATE {table} SET owner = 'director' WHERE owner IS NULL OR owner = ''"))


def _migrate_absences(engine):
    """부재 칸 정리 이전의 기록 — 반차(half)는 부재 시간대로, 대결자(deputy)는 메모 끝에 '대결: …'로 옮긴다.
    옮긴 칸은 비우므로 여러 번 돌아도 같다."""
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT id, half, deputy, time_range, note FROM absences "
                                 "WHERE (half IS NOT NULL AND half <> '') OR (deputy IS NOT NULL AND deputy <> '')")).all()
        for aid, half, deputy, time_range, note in rows:
            note = note or ''
            if deputy:
                note = (note + '\n' if note else '') + f'대결: {deputy}'
            conn.execute(text("UPDATE absences SET time_range = :t, note = :n, half = '', deputy = '' WHERE id = :i"),
                         {'t': time_range or half or '', 'n': note, 'i': aid})


def _link_source_history(engine):
    """AI 할 일로 만든 업무(tasks.source_history_id)에 그 기록이 걸려 있지 않으면 건다 — 예전에 만든 업무도
    새 업무 이력에서 원래 기록이 보이게. 이미 걸린 것은 건너뛰므로 여러 번 돌아도 같다."""
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO history_tasks (history_id, task_id) "
            "SELECT t.source_history_id, t.id FROM tasks t JOIN history h ON h.id = t.source_history_id "
            "WHERE (h.task_id IS NULL OR h.task_id <> t.id) AND NOT EXISTS ("
            "  SELECT 1 FROM history_tasks ht WHERE ht.history_id = t.source_history_id AND ht.task_id = t.id)"))


def _backfill_assignees(engine):
    """담당자를 여러 명 둘 수 있게 되기 전의 업무 — owner(이름)·assignee_id 를 task_assignees 로 옮긴다.
    담당자 행이 하나도 없는 업무만 채우므로 여러 번 돌아도 같다."""
    import re
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT id, owner, assignee_id FROM tasks WHERE owner IS NOT NULL AND owner <> '' "
            "AND id NOT IN (SELECT task_id FROM task_assignees)")).all()
        for tid, owner, uid in rows:
            names = list(dict.fromkeys(n.strip() for n in re.split(r'[,/;]', owner) if n.strip()))
            for i, name in enumerate(names):
                conn.execute(TaskAssignee.__table__.insert().values(
                    task_id=tid, name=name[:100], user_id=(uid or '') if i == 0 else '', pos=i))


def _merge_todos_into_tasks(engine):
    """예전 '할 일'(todos)을 업무로 옮긴다 — 업무에 속했던 할 일은 그 업무의 하위 업무, 단독 할 일은 최상위 업무.
    완료 여부 → 상태(완료/진행중), 담당자 이름 → owner. 옮긴 행은 todos 에서 지운다(한 트랜잭션)."""
    with engine.begin() as conn:
        rows = conn.execute(Todo.__table__.select().order_by(Todo.__table__.c.id)).mappings().all()
        for r in rows:
            conn.execute(Task.__table__.insert().values(
                title=r['title'], parent_id=r['task_id'], due_date=r['due_date'] or '',
                status='완료' if r['done'] else '진행중', done_at=r['done_at'], owner=r['assignee_name'] or '',
                assignee_id=r['assignee_id'] or '', created_by=r['created_by'] or '',
                source_history_id=r['source_history_id'], description='', tags='', start_date='',
                created_at=r['created_at'] or _now(), updated_at=_now()))
        if rows:
            conn.execute(text('DELETE FROM todos'))


# 예전 버전에서 NOT NULL 이던 컬럼 중 지금은 비워둘 수 있게 된 것 (임원 동향은 업무가 없다)
_NULLABLE_NOW = [('history', 'task_id'), ('references_', 'task_id')]


def _relax_not_null(engine):
    """예전 DB 의 NOT NULL 제약을 푼다. PostgreSQL 은 ALTER 한 줄, SQLite 는 ALTER 로 못 바꾸므로
    SQLite 공식 절차대로 새 테이블을 만들어 옮긴 뒤 이름을 바꾼다(외래키 검사를 잠시 끄고, 데이터·id 그대로)."""
    insp = inspect(engine)
    for table_name, col_name in _NULLABLE_NOW:
        cols = {c['name']: c for c in insp.get_columns(table_name)}
        if col_name not in cols or cols[col_name]['nullable']:
            continue
        if engine.dialect.name == 'postgresql':
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table_name} ALTER COLUMN {col_name} DROP NOT NULL'))
            continue
        if engine.dialect.name != 'sqlite':
            continue
        table = Base.metadata.tables[table_name]
        tmp_name = f'{table_name}__rebuild'
        # 외래키가 가리키는 다른 테이블들도 같은 MetaData 에 있어야 CREATE 문을 만들 수 있다
        target = MetaData()
        for other in Base.metadata.sorted_tables:
            if other.name != table_name:
                other.to_metadata(target)
        tmp = table.to_metadata(target, name=tmp_name)
        for idx in list(tmp.indexes):  # 인덱스 이름은 DB 전체에서 유일 — 옛 테이블을 지운 뒤 다시 만든다
            tmp.indexes.discard(idx)
        shared = [c for c in table.columns.keys() if c in cols]
        col_list = ', '.join(shared)
        with engine.connect() as conn:
            # 이 PRAGMA 는 트랜잭션 밖에서만 먹는다 — 바로 commit 해 트랜잭션을 닫고 시작
            conn.exec_driver_sql('PRAGMA foreign_keys=OFF')
            conn.commit()
            try:
                with conn.begin():
                    conn.execute(text(f'DROP TABLE IF EXISTS {tmp_name}'))
                    tmp.create(conn)
                    conn.execute(text(f'INSERT INTO {tmp_name} ({col_list}) SELECT {col_list} FROM {table_name}'))
                    conn.execute(text(f'DROP TABLE {table_name}'))
                    conn.execute(text(f'ALTER TABLE {tmp_name} RENAME TO {table_name}'))
                    for idx in table.indexes:
                        idx.create(conn)
            finally:
                conn.exec_driver_sql('PRAGMA foreign_keys=ON')
                conn.commit()


def _legacy_sqlite_notice(engine):
    """PostgreSQL 로 옮겼는데 예전 SQLite 기록이 남아 있고 새 DB 는 비어 있으면, 옮기는 방법을 로그로 알린다."""
    legacy = os.path.join(DATA_DIR, 'exec_org.db')
    if engine.dialect.name == 'sqlite' or not os.path.exists(legacy):
        return
    try:
        with engine.connect() as conn:
            empty = all(conn.execute(text(f'SELECT COUNT(*) FROM {t}')).scalar() == 0 for t in ('history', 'people'))
    except Exception:  # noqa: BLE001
        return
    if empty:
        logging.getLogger(__name__).warning(
            '업무 기록 DB(PostgreSQL)가 비어 있고 예전 SQLite 기록(data/exec_org.db)이 있습니다. '
            '옮기려면: docker compose exec app python scripts/migrate_to_postgres.py')


engine = make_engine()
_legacy_sqlite_notice(engine)
class AppSession(Session):
    """휴지통 항목은 명시적으로 요청한 세션에서만 조회한다."""


SessionLocal = sessionmaker(bind=engine, class_=AppSession, expire_on_commit=False, future=True)


@event.listens_for(AppSession, 'do_orm_execute')
def _hide_trashed(state):
    if not state.is_select or state.session.info.get('include_deleted') or state.execution_options.get('include_deleted'):
        return
    # 일반 목록뿐 아니라 검색의 하위 쿼리·집계·첨부 다운로드에도 같은 규칙을 적용한다.
    tasks = Task.__table__.c
    history = HistoryEntry.__table__.c
    active_tasks = select(tasks.id).where(tasks.deleted_at.is_(None))
    active_history = select(history.id).where(history.deleted_at.is_(None))
    state.statement = state.statement.options(
        with_loader_criteria(Task, lambda cls: cls.deleted_at.is_(None), include_aliases=True),
        with_loader_criteria(HistoryEntry, lambda cls: cls.deleted_at.is_(None), include_aliases=True),
        with_loader_criteria(Reference,
            (Reference.task_id.is_(None) | Reference.task_id.in_(active_tasks)) &
            (Reference.history_id.is_(None) | Reference.history_id.in_(active_history)), include_aliases=True),
        with_loader_criteria(TaskLink,
            TaskLink.src_id.in_(active_tasks) & TaskLink.dst_id.in_(active_tasks), include_aliases=True),
    )


@contextmanager
def transaction(session=None):
    """session 을 받으면 같은 트랜잭션에 참여하고, 없으면 성공 시 한 번만 commit 한다.
    파일처럼 DB 밖에서 만든 자원은 rollback_callbacks 에 정리 함수를 등록한다."""
    if session is not None:
        yield session
        return
    with SessionLocal() as s:
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            for cleanup in reversed(s.info.pop('rollback_callbacks', [])):
                try:
                    cleanup()
                except OSError:
                    logging.getLogger(__name__).exception('롤백 후 파일 정리 실패')
            raise


def configure(url: str):
    """테스트 등에서 다른 DB 로 전환할 때 사용."""
    global engine
    engine = make_engine(url)
    SessionLocal.configure(bind=engine)
