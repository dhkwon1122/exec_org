"""업무 이력·참고자료 관리 시스템 (exec_org).

실행:  python app.py   → http://localhost:8050
운영:  gunicorn app:server -b 0.0.0.0:8050 --workers 2

모든 화면·데이터·파일은 임원조직 담당자로 로그인해야 열린다(services/auth.py).
"""
import os
import secrets
import time
from datetime import timedelta
from html import escape
from urllib.parse import urlencode, urlparse

import dash
import dash_bootstrap_components as dbc
import flask
from dash import Input, Output, State, callback, ctx, dcc, html
from flask.sessions import SecureCookieSessionInterface

import components.todo_ui  # noqa: F401  업무 체크/삭제 공용 콜백 등록
from services import mailbox
from components.history_actions import history_edit_modal, history_link_modal, todo_review_modal  # 이력 수정·삭제·AI 할 일 등록 공용 콜백
from components.mail_ui import compose_modal  # 메일 보내기 창 (화면은 'mail-draft' 에 초안을 넣어 연다)
from components import doc_ui, ui  # doc_ui: 문서 합치기·나누기 창 (문서 카드의 단추가 연다), ui: 검색·자료 탭
from services import auth, confluence_watch, doc_versions, doc_worker, embed, morning_digest, sso, store, users
from components.record_tools import layout as record_tools_layout
from components.record_compose import layout as record_compose_layout
from components import task_compose  # 어느 화면에서든 업무 추가 (사이드바·휴대폰 떠 있는 단추)
from services.db import DATA_DIR


def _secret_key() -> str:
    """세션 서명 키. SESSION_SECRET(tea-meeting-agenda 와 같은 이름) 또는 FLASK_SECRET_KEY 가 없으면 data/.flask_secret_key 에 한 번 만들어 재사용한다
    (gunicorn 워커가 여럿이어도 같은 키를 쓰도록 파일에 고정, O_EXCL 로 한 워커만 생성)."""
    env = (os.environ.get('SESSION_SECRET') or os.environ.get('FLASK_SECRET_KEY') or '').strip()
    if env:
        return env
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, '.flask_secret_key')
    for _ in range(50):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            with open(path) as f:
                key = f.read().strip()
            if key:
                return key
            time.sleep(0.1)  # 다른 워커가 막 만들고 아직 쓰는 중
            continue
        key = secrets.token_hex(32)
        with os.fdopen(fd, 'w') as f:
            f.write(key)
        return key
    raise RuntimeError('세션 키 파일을 읽을 수 없습니다: ' + path)


app = dash.Dash(
    __name__,
    use_pages=True,
    external_stylesheets=[dbc.themes.BOOTSTRAP, dbc.icons.BOOTSTRAP],
    suppress_callback_exceptions=True,
    title='업무 기록',
)
app.index_string = app.index_string.replace('{%favicon%}',
    '<link rel="icon" type="image/svg+xml" href="/assets/brand-mark.svg">')
server = app.server

# 리버스 프록시(deploy/nginx.conf)가 정확히 N홉 앞에 있을 때만 TRUSTED_PROXY_COUNT=N 으로 켠다 —
# 로그인 시도 제한이 실제 클라이언트 IP 를 구분하게 된다. 프록시 없이 직접 노출된 환경에서 켜면
# 클라이언트가 X-Forwarded-For 를 위조할 수 있으므로 기본은 꺼둔다 (Researcher-board 와 같은 방식).
_TRUSTED_PROXY_COUNT = int(os.environ.get('TRUSTED_PROXY_COUNT', '0'))
if _TRUSTED_PROXY_COUNT > 0:
    from werkzeug.middleware.proxy_fix import ProxyFix
    server.wsgi_app = ProxyFix(server.wsgi_app, x_for=_TRUSTED_PROXY_COUNT, x_proto=_TRUSTED_PROXY_COUNT,
                               x_host=_TRUSTED_PROXY_COUNT)
server.secret_key = _secret_key()


class _RequestAwareSession(SecureCookieSessionInterface):
    """세션 쿠키의 Secure 속성을 실제 접속 방식으로 정한다 — https 면 Secure, http 면 일반 쿠키.
    SESSION_COOKIE_SECURE=true 고정값은 http 로 접속하면 브라우저가 쿠키를 버려 로그인이 아예 안 된다
    (People in SAIT 의 .env 를 복사하면 이 값이 딸려 오기 쉽다). 그래서 설정값 대신 요청을 본다.
    리버스 프록시 뒤라면 TRUSTED_PROXY_COUNT 로 X-Forwarded-Proto 를 반영한다."""

    def get_cookie_secure(self, app):
        return flask.has_request_context() and flask.request.is_secure


server.session_interface = _RequestAwareSession()
server.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(hours=int(os.environ.get('SESSION_LIFETIME_HOURS', '8'))),
    # 같은 서버의 People in SAIT(8501)도 Flask 기본 쿠키 이름 'session' 을 쓴다. 브라우저 쿠키는 포트를
    # 구분하지 않아 이름이 같으면 서로 덮어써 로그인 토큰이 사라진다("페이지가 만료되었습니다") —
    # 이 앱만의 이름을 쓴다.
    SESSION_COOKIE_NAME=os.environ.get('SESSION_COOKIE_NAME', 'exec_org_session'),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    MAX_CONTENT_LENGTH=int(os.environ.get('MAX_CONTENT_LENGTH', str(80 * 1024 * 1024))),
)

# 세션이 만료된 상태에서 화면을 조작하면(401) 로그인 화면으로 보낸다
app.index_string = app.index_string.replace('</head>', '''<script>
(function(){var f=window.fetch;window.fetch=function(){return f.apply(this,arguments).then(function(r){
if(r.status===401){window.location.href='/login';}return r;});};})();
</script></head>''')

_PUBLIC_PREFIXES = ('/login', '/auth/sso', '/healthz', '/_dash-component-suites/', '/_favicon.ico', '/assets/')


@server.route('/healthz')
def healthz():
    # 컨테이너 헬스체크용 — 내용 없이 상태만
    return 'ok'


@server.route('/todos')
def todos_moved():
    # 예전 '내 업무' 화면 — 업무 화면의 '내 업무' 보기로 옮겼다 (즐겨찾기용)
    return flask.redirect('/?view=mine')


@server.before_request
def _require_login():
    path = flask.request.path
    if path.startswith(_PUBLIC_PREFIXES):
        return None
    if auth.current_user() is None:
        flask.session.pop('user', None)  # 역할이 바뀐 경우 세션도 정리
        if path.startswith('/_dash-') or flask.request.method != 'GET':
            return flask.Response('로그인이 필요합니다.', status=401)
        return flask.redirect('/login')
    return None


@server.before_request
def _note_activity():
    """사용자 입력이 있었다고 남긴다 — 쉬는 시간 첨부 요약(services/doc_worker.py)이 이걸 보고 기다린다.
    사이드바 1분 갱신(app-tick)만 있는 요청은 사람이 한 것이 아니므로 치지 않는다."""
    path = flask.request.path
    if path.startswith(_PUBLIC_PREFIXES) or auth.current_user() is None:
        return None
    if path == '/_dash-update-component':
        changed = (flask.request.get_json(silent=True) or {}).get('changedPropIds') or []
        if changed and all(c.startswith('app-tick.') for c in changed):
            return None
    elif path.startswith('/_'):  # /_dash-layout·/_reload-hash(개발 모드 자동 새로고침 확인) 등 브라우저가 알아서 부르는 것
        return None
    doc_worker.touch()
    return None


@server.after_request
def _no_cache(resp):
    # 민감 정보가 담긴 화면·응답이 브라우저/프록시 캐시에 남지 않도록
    if not flask.request.path.startswith('/_dash-component-suites/'):
        resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['X-Frame-Options'] = 'SAMEORIGIN'
    return resp


_LOGIN_HTML = '''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>업무 기록 · 로그인</title>
<link rel="icon" type="image/svg+xml" href="/assets/brand-mark.svg"><link rel="stylesheet" href="{css}"><link rel="stylesheet" href="/assets/style.css"></head>
<body><div class="login-wrap"><div class="login-card">
<div class="d-flex align-items-center gap-2 mb-1"><span class="app-brand-mark"><img src="/assets/brand-mark.svg" width="32" height="32" alt=""></span>
<h4 class="mb-0">업무 기록</h4></div><p class="text-muted small mb-4">{hint}</p>
{error}
{body}
</div></div></body></html>'''
_SSO_BUTTON = '<a class="btn btn-primary w-100" href="/auth/sso">AD 계정으로 로그인 (SSO)</a>'
_PASSWORD_FORM = '''<form method="post" action="/login" autocomplete="on">
<div class="mb-3"><label class="form-label">아이디</label>
<input class="form-control" name="user_id" value="{user_id}" autofocus required></div>
<div class="mb-3"><label class="form-label">비밀번호</label>
<input class="form-control" type="password" name="password" required></div>
<button class="btn {btn} w-100" type="submit">로그인</button>
</form>'''

# 로그인 실패 사유 코드 → 화면 문구. POST 결과를 /login?error=코드 로 리다이렉트해서 보여준다
# (tea-meeting-agenda 와 같은 방식 — 새로고침해도 폼이 다시 전송되지 않는다).
_LOGIN_ERRORS = {
    'invalid': '아이디 또는 비밀번호가 올바르지 않습니다.',
    'locked': '로그인 실패가 반복되어 잠시 막혔습니다. 10분 뒤 다시 시도하세요.',
    'must_change_password': '임시 비밀번호 상태입니다. 새 비밀번호를 정한 뒤 들어갑니다.',
    'role': '임원조직 담당자만 사용할 수 있는 시스템입니다.',
    'userdb': '계정 DB 에 연결할 수 없습니다. 관리자에게 문의하세요 (scripts/auth_check.py 로 진단).',
    'origin': '다른 사이트에서 보낸 로그인 요청이라 거부했습니다. 주소창에 이 시스템 주소를 직접 입력해 접속하세요.',
    'cookie': ('로그인은 성공했지만 브라우저가 로그인 쿠키를 저장하지 않았습니다. '
               '브라우저의 쿠키 차단 설정이나 사내 프록시 설정을 확인하세요.'),
    # AD SSO (services/sso.py)
    'sso_failed': 'SSO 로그인을 확인하지 못했습니다. 다시 시도하고, 계속되면 관리자에게 문의하세요.',
    'sso_expired': 'SSO 로그인 정보가 만료되었습니다. 다시 로그인하세요.',
    'sso_nonce': 'SSO 로그인 요청이 만료되었거나 이 브라우저에서 시작한 요청이 아닙니다. 다시 로그인하세요.',
    'sso_keys': 'SSO 서명 인증서를 확인할 수 없습니다. 관리자에게 문의하세요 (SSO_CERT_FILE / SSO_JWKS_URL).',
    'sso_claims': 'SSO 로그인 정보에 로그인 ID 가 없습니다. 관리자에게 문의하세요 (SSO_CLAIM_LOGIN_ID).',
    'sso_unknown': '계정이 없습니다. 업무 기록 담당자에게 계정을 요청하세요.',
    'sso_only': 'AD 계정(SSO)으로만 로그인할 수 있습니다.',
}


def _login_page(error_code: str = '', user_id: str = ''):
    if sso.enabled():
        hint = 'AD 계정으로 로그인하세요 (임원조직 담당자 전용).'
    else:
        hint = '계정으로 로그인하세요 (임원조직 담당자 전용).'
    parts = [_SSO_BUTTON] if sso.enabled() else []
    if sso.password_login_allowed():
        if parts:
            parts.append('<div class="text-center text-muted small my-3">또는</div>')
        parts.append(_PASSWORD_FORM.format(user_id=escape(user_id),
                                           btn='btn-outline-secondary' if sso.enabled() else 'btn-primary'))
    error = _LOGIN_ERRORS.get(error_code, '')
    body = _LOGIN_HTML.format(
        css=dbc.themes.BOOTSTRAP, hint=hint, body='\n'.join(parts),
        error=f'<div class="alert alert-danger py-2 small">{escape(error)}</div>' if error else '')
    return flask.Response(body, mimetype='text/html')


def _cross_site_post() -> bool:
    """다른 사이트가 사용자 브라우저로 로그인 폼을 몰래 보내는 것(login CSRF) 차단.
    로그인 전에는 쿠키에 아무것도 저장하지 않으므로(쿠키가 사라져 '만료'되는 일이 없도록),
    토큰 대신 브라우저가 붙이는 Origin/Referer 의 호스트가 이 서버와 같은지만 본다.
    둘 다 없으면(일부 브라우저·도구) 막지 않는다."""
    src = flask.request.headers.get('Origin') or flask.request.headers.get('Referer') or ''
    if not src or src == 'null':
        return False
    return urlparse(src).netloc.lower() != flask.request.host.lower()


@server.route('/login', methods=['GET', 'POST'])
def login():
    if flask.request.method == 'GET':
        if auth.current_user():
            return flask.redirect('/')
        return _login_page(flask.request.args.get('error', ''), flask.request.args.get('user_id', ''))
    if not sso.password_login_allowed():
        return flask.redirect('/login?' + urlencode({'error': 'sso_only'}))
    form = flask.request.form
    user_id = form.get('user_id', '').strip()
    if _cross_site_post():
        print(f"[login] 거부(출처 불일치): Origin={flask.request.headers.get('Origin')!r} "
              f"Referer={flask.request.headers.get('Referer')!r} Host={flask.request.host!r}", flush=True)
        return flask.redirect('/login?' + urlencode({'error': 'origin'}))
    user, code = auth.login(user_id, form.get('password', ''), client=flask.request.remote_addr or '')
    if code == 'must_change_password':
        print(f'[login] 임시 비밀번호 → 새 비밀번호 정하기 user_id={user_id!r}', flush=True)
        return flask.redirect('/login/password')
    if user is None:
        print(f'[login] 실패 user_id={user_id!r} 사유={code} client={flask.request.remote_addr}', flush=True)
        return flask.redirect('/login?' + urlencode({'error': code, 'user_id': user_id}))
    print(f'[login] 성공 user_id={user_id!r}', flush=True)
    # 세션 쿠키가 브라우저에 실제로 저장됐는지 한 번 확인하고 들어간다
    return flask.redirect('/login/check')


_PASSWORD_HTML = '''<form method="post" action="/login/password" autocomplete="off">
<div class="mb-3"><label class="form-label">지금 비밀번호{temp}</label>
<input class="form-control" type="password" name="current" autocomplete="current-password" autofocus required></div>
<div class="mb-3"><label class="form-label">새 비밀번호 ({min}자 이상)</label>
<input class="form-control" type="password" name="new" autocomplete="new-password" minlength="{min}" required></div>
<div class="mb-3"><label class="form-label">새 비밀번호 확인</label>
<input class="form-control" type="password" name="confirm" autocomplete="new-password" minlength="{min}" required></div>
<button class="btn btn-primary w-100" type="submit">비밀번호 바꾸기</button>
</form>{back}'''


def _password_page(uid: str, error: str = '', status: int = 200):
    pending = not auth.current_user()
    hint = (f"{escape(uid)} — 임시 비밀번호입니다. 새 비밀번호를 정하면 바로 들어갑니다." if pending
            else f'{escape(uid)} — 비밀번호 바꾸기')
    form = _PASSWORD_HTML.format(min=users.MIN_PASSWORD, temp=' (받은 임시 비밀번호)' if pending else '',
                                 back='' if pending else '<div class="text-center mt-3"><a class="small" href="/">'
                                                         '돌아가기</a></div>')
    body = _LOGIN_HTML.format(css=dbc.themes.BOOTSTRAP, hint=hint, body=form,
                              error=f'<div class="alert alert-danger py-2 small">{escape(error)}</div>' if error else '')
    return flask.Response(body, status=status, mimetype='text/html')


@server.route('/login/password', methods=['GET', 'POST'])
def change_password():
    """비밀번호 바꾸기 — 임시 비밀번호로 막 로그인한 사람, 또는 로그인한 사람(설정 > 계정의 링크)."""
    uid = auth.password_change_user()
    if not uid:
        return flask.redirect('/login')
    if flask.request.method == 'GET':
        return _password_page(uid)
    if _cross_site_post():
        return flask.redirect('/login?' + urlencode({'error': 'origin'}))
    form = flask.request.form
    if form.get('new', '') != form.get('confirm', ''):
        return _password_page(uid, '새 비밀번호가 서로 다릅니다.', 400)
    try:
        auth.finish_password_change(form.get('current', ''), form.get('new', ''))
    except (ValueError, users.UserDBError) as e:
        return _password_page(uid, str(e), 400)
    print(f'[login] 비밀번호 바꿈 user_id={uid!r}', flush=True)
    return flask.redirect('/login/check')


@server.route('/login/check')
def login_check():
    if auth.current_user():
        return flask.redirect('/')
    print('[login] 로그인 직후인데 세션 쿠키가 돌아오지 않음 — 브라우저/프록시가 쿠키를 버림', flush=True)
    return flask.redirect('/login?' + urlencode({'error': 'cookie'}))


@server.route('/auth/sso')
def sso_start():
    """AD SSO 1단계 — ADFS 로그인 화면으로 보낸다 (services/sso.py)."""
    if not sso.enabled():
        return flask.redirect('/login')
    return sso.authorize_response()


@server.route(sso.CALLBACK_PATH, methods=['POST'])
def sso_callback():
    """AD SSO 2~5단계 — ADFS 가 POST 로 보낸 id_token 을 검증하고 로그인 세션을 만든다.
    ADFS(다른 사이트)가 보내는 POST 이므로 _cross_site_post 출처 확인 대신 nonce 로 이 브라우저에서
    시작한 로그인인지 확인한다."""
    if not sso.enabled():
        return flask.redirect('/login')
    try:
        identity = sso.handle_callback()
    except sso.SSOError as e:
        print(f'[sso] 실패 사유={e.code} {e} client={flask.request.remote_addr}', flush=True)
        return sso.clear_nonce(flask.redirect('/login?' + urlencode({'error': e.code})))
    user, code = auth.sso_login(identity)
    if user is None:
        print(f"[sso] 실패 login_id={identity['login_id']!r} 사유={code}", flush=True)
        return sso.clear_nonce(flask.redirect('/login?' + urlencode({'error': code})))
    print(f"[sso] 성공 user_id={user['user_id']!r} dept={identity.get('dept', '')!r}", flush=True)
    return sso.clear_nonce(flask.redirect('/login/check'))


@server.route('/logout')
def logout():
    auth.logout()
    return flask.redirect('/login')


@server.route('/files/<int:ref_id>')
def download_file(ref_id: int):
    ref = store.get_reference(ref_id)
    path = store.upload_abspath(ref['file_path']) if ref and ref['kind'] == 'file' else None
    if not path:
        flask.abort(404)
    return flask.send_file(path, as_attachment=True, download_name=ref['file_name'] or os.path.basename(path))


@server.route('/mail-files/<int:att_id>')
def download_mail_file(att_id: int):
    """받은 메일 첨부 내려받기 (로그인 필요 — _require_login)."""
    att = doc_versions.get(att_id)
    path = store.upload_abspath(att['file_path']) if att else None
    if not path:
        flask.abort(404)
    return flask.send_file(path, as_attachment=True, download_name=att['filename'])


_NAV = [
    ('업무', '/', 'bi-check2-square', 'work'),
    ('사람', '/people', 'bi-people', 'people'),
    ('메일', '/inbox', 'bi-inbox', 'mail'),
    ('캘린더', '/calendar', 'bi-calendar3', 'calendar'),
    ('검색·자료', '/search', 'bi-search', 'find'),
    ('통합 보고서', '/reports', 'bi-file-earmark-text', 'reports'),
]


def _review_count() -> int:
    try:
        return mailbox.counts().get('review', 0) + mailbox.auto_check_count()  # 자동 분류 확인 대기도
    except Exception:  # noqa: BLE001  메뉴 숫자 때문에 화면이 안 뜨면 안 된다
        return 0


def _confluence_count() -> int:
    try:
        return confluence_watch.unseen_count()
    except Exception:  # noqa: BLE001
        return 0


def _sidebar():
    """왼쪽 사이드바 (좁은 화면에선 위쪽 가로 메뉴 — assets/style.css). 받은 메일은 확인할 건수를 붙인다
    (화면 이동·메일 처리·1분마다 다시 셈 — _refresh_inbox_count)."""
    user = auth.current_user() or {}
    name = user.get('name', '')
    review = _review_count()
    links = []
    for label, href, icon, active in _NAV:
        count = html.Span(review or '', id='nav-inbox-count', className='nav-count hot' if review else 'nav-count',
                          title='확인할 메일') if href == '/inbox' else None
        if active == 'find':  # 컨플루언스가 이 메뉴 안에 있으므로 안 본 변경 수를 여기에
            n = _confluence_count()
            count = html.Span(n or '', id='nav-conf-count', className='nav-count hot' if n else 'nav-count',
                              title='안 본 컨플루언스 변경')
        links.append(dbc.NavLink([html.I(className=f'bi {icon}', **{'aria-hidden': 'true'}), html.Span(label), count], href=href,
                                 active=False, id=f'nav-{active}'))
    return html.Aside([
        html.A([html.Span(html.Img(src='/assets/brand-mark.svg', alt='', width=32, height=32), className='app-brand-mark'), html.Span('업무 기록')],
               href='/', className='app-brand'),
        html.Button([html.I(className='bi bi-list me-1'), '메뉴'], id='nav-toggle',
                   className='btn btn-outline-secondary mobile-nav-toggle', **{'aria-label': '전체 메뉴', 'aria-expanded': 'false'}),
        dbc.Collapse([html.Div([ui.record_button(context='global', className='w-100'),
                                task_compose.open_button(context='global', className='w-100')],
                               className='d-grid gap-2 mb-3'),
                      dbc.Nav(links, vertical=True, className='app-nav'),
            dbc.Nav([dbc.NavLink([html.I(className='bi bi-gear me-2'), '설정'], href='/settings', id='nav-settings'),
                     dbc.NavLink([html.I(className='bi bi-trash3 me-2'), '휴지통'], href='/trash', active='exact')],
                    vertical=True, className='app-nav nav-utilities mt-4')], id='nav-collapse', className='nav-collapse'),
        html.Div([
            html.Span(name[:1] or '?', className='avatar'),
            html.Span(name, className='user-name'),
            html.A('로그아웃', href='/logout'),
        ], className='app-user'),
    ], className='app-sidebar')


def serve_layout():
    # 요청마다 다시 만들어 로그인한 사용자 이름을 보여준다
    return html.Div([
        dcc.Store(id='todo-changed', data=0),  # 업무 체크/추가/삭제 시 증가 (components/todo_ui.py)
        dcc.Store(id='history-changed', data=0),  # 이력 수정/삭제 시 증가 (components/history_actions.py)
        history_edit_modal(), record_compose_layout(), task_compose.layout(),
        todo_review_modal(),
        history_link_modal(),
        dcc.Store(id='mail-draft'),
        dcc.Store(id='mail-changed', data=0),  # 받은 메일을 처리하면 증가 → 사이드바 숫자를 다시 셈
        dcc.Store(id='conf-changed', data=0),  # 컨플루언스 변경을 확인하면 증가 → 사이드바 숫자 (pages/confluence.py)
        dcc.Location(id='app-url'),
        dcc.Interval(id='app-tick', interval=60_000),
        compose_modal(),
        doc_ui.doc_tools_modal(),
        record_tools_layout(), dcc.Location(id='app-location', refresh=False),
        html.Div([
            _sidebar(),
            html.Main(dbc.Container(dash.page_container, fluid=True), className='app-main'),
        ], className='app-shell'),
        html.Div([  # 휴대폰 — 어느 화면에서든 기록·업무 추가 (사이드바가 접혀 있어서)
            ui.record_button(context='float', label='기록', className='me-2'),
            task_compose.open_button(context='float', label='업무', color='light', outline=False,
                                     className='border'),
        ], className='mobile-quick-actions'),
    ])


@callback(Output('nav-collapse', 'is_open'), Output('nav-toggle', 'aria-expanded'),
          Input('nav-toggle', 'n_clicks'), Input('app-location', 'pathname'), State('nav-collapse', 'is_open'))
def toggle_nav(clicks, path, opened):
    value = not opened if ctx.triggered_id == 'nav-toggle' and clicks else False
    return value, str(value).lower()


app.layout = serve_layout


@app.callback(dash.Output('nav-inbox-count', 'children'), dash.Output('nav-inbox-count', 'className'),
              dash.Input('app-url', 'pathname'), dash.Input('mail-changed', 'data'), dash.Input('app-tick', 'n_intervals'))
def _refresh_inbox_count(*_):
    """사이드바 '받은 메일'의 확인 필요 건수 — 화면을 옮길 때, 메일을 처리할 때, 1분마다."""
    n = _review_count()
    return (n or ''), 'nav-count hot' if n else 'nav-count'


@app.callback(dash.Output('nav-find', 'active'), dash.Input('app-url', 'pathname'))
def _mark_find_nav(pathname):
    """'검색·자료' 메뉴는 이력 검색·참고자료·컨플루언스 어느 화면에서든 켜져 있다."""
    return (pathname or '') in ui.FIND_PATHS


@app.callback(dash.Output('nav-conf-count', 'children'), dash.Output('nav-conf-count', 'className'),
              dash.Input('app-url', 'pathname'), dash.Input('app-tick', 'n_intervals'),
              dash.Input('conf-changed', 'data'))
def _refresh_conf_count(*_):
    """사이드바 '컨플루언스'의 안 본 변경 수."""
    n = _confluence_count()
    return (n or ''), 'nav-count hot' if n else 'nav-count'


# POP3 받은 메일 주기 확인 (MAIL_POP3_* 설정 시, 여러 워커 중 하나만)
mailbox.start_poller()
morning_digest.start()
# 사용자 입력이 한동안 없으면 요약하지 않은 첨부 문서를 백그라운드에서 요약 (DOC_SUMMARY_IDLE_MINUTES, 0 이면 끔)
doc_worker.start()
# 지켜보는 컨플루언스 공간·페이지의 변경 확인 (CONFLUENCE_WATCH_MINUTES, 0 이면 끔)
confluence_watch.start()
# 의미 검색 색인 — 이력·첨부 문서·참고자료를 임베딩 서버로 벡터화해 둔다 (EMBED_BASE_URL, 비우면 끔)
embed.start()



@callback(*[Output('nav-' + name, 'active') for name in ('work', 'people', 'mail', 'calendar', 'reports', 'settings')],
          Input('app-url', 'pathname'))
def section_active(path):
    path = path or '/'
    return (path in ('/', '/followups', '/reporting') or path.startswith('/task/'),
            path == '/leaders' or path.startswith('/leaders/') or path.startswith('/people'),
            path in ('/inbox', '/outbox', '/mail-series'), path == '/calendar', path == '/reports',
            path in ('/settings', '/glossary', '/formats'))


if __name__ == '__main__':
    app.run(debug=os.environ.get('DASH_DEBUG', '1') == '1', host='0.0.0.0', port=int(os.environ.get('PORT', 8050)))
