"""검색·참고자료에서 공유하는 자동 준비 현황. 화면에서는 작업을 예약하고 백그라운드가 처리한다."""
import dash_bootstrap_components as dbc
from dash import Input, MATCH, Output, callback, ctx, dcc, html

from services import search_index


def _id(kind, scope):
    return {'type': f'index-{kind}', 'scope': scope}


def _render(state):
    if not state['configured']:
        return html.Div('의미 검색이 설정되면 기존 자료도 자동으로 준비합니다. 키워드 검색은 계속 사용할 수 있습니다.',
                        className='small text-muted')
    total, indexed = state.get('total', 0), state.get('indexed', 0)
    failed = state['failed']
    waiting = state['pending_files'] or indexed < total or state.get('pending_updates', 0)
    status = '확인 필요' if failed or state.get('ok') is False else '자동 준비 중' if waiting \
        else '검색 준비 완료' if state.get('ok') else '자동 준비 대기'
    color = 'warning' if failed or state.get('ok') is False else 'info' if waiting else 'success'
    return html.Div([
        dbc.Badge(status, color=color, text_color='dark' if color in ('warning', 'info') else None,
                  className='mb-2'),
        html.Div(f"검색 색인 {indexed:,} / {total:,}건", className='small'),
        dbc.Progress(value=100 * min(indexed, total) / total if total else 0,
                     color='info' if waiting else 'success', className='my-1', style={'height': '5px'}),
        html.Div(f"파일 본문 {state['files_ready']:,} / {state['files_total']:,}개 · 읽기 대기 {state['pending_files']:,}개",
                 className='small text-muted'),
        html.Div(f"변경 반영 대기 {state['pending_updates']:,}건", className='small text-muted')
        if state.get('pending_updates') else None,
        html.Div(state.get('error'), className='small text-danger text-break mt-2')
        if state.get('ok') is False else None,
        html.Div('일부 파일은 본문을 읽지 못해 제목·요약만 검색될 수 있습니다.', className='small text-muted mt-1')
        if any(issue['kind'] != 'server' for issue in state['issues']) else None,
        html.Div(f"마지막 확인 {state['at']}", className='small text-muted mt-2') if state.get('at') else None,
    ])


def _failures(state):
    issues = [html.Li([
        html.Div(issue['title'], className='fw-semibold text-break'),
        html.Div(issue['error'], className='text-break'),
        html.Small(f"자동 재시도 예정: {issue['retry_at'].replace('T', ' ')}" if issue['retry_at']
                   else '원인을 해결한 뒤 다시 시도할 수 있습니다.', className='text-muted'),
    ], className='mb-2') for issue in state['issues']]
    return [html.Ul(issues, className='ps-3 mb-0'),
            html.Small('최근 10건 표시', className='text-muted') if state['failed'] > 10 else None]


def layout(scope):
    state = search_index.overview()
    return dbc.Card(dbc.CardBody([
        html.Div([html.I(className='bi bi-arrow-repeat me-1'), '검색 자료 준비'], className='fw-semibold mb-2'),
        html.Div(_render(state), id=_id('body', scope)),
        html.Details([
            html.Summary(f"실패 내역 {state['failed']:,}건", id=_id('failure-title', scope)),
            html.Div(_failures(state), id=_id('failures', scope)),
        ], id=_id('failure-details', scope), className='small mt-2',
           style={} if state['failed'] else {'display': 'none'}),
        dbc.Button('실패 항목 다시 시도', id=_id('retry', scope), color='secondary', outline=True, size='sm',
                   disabled=not state['configured'] or not (state['failed'] or state.get('ok') is False),
                   className='mt-2'),
        html.Div(id=_id('notice', scope), role='status', **{'aria-live': 'polite'}, className='small text-muted mt-1'),
        dcc.Interval(id=_id('tick', scope), interval=10000),
    ]), className='mb-3')


@callback(Output(_id('body', MATCH), 'children'), Output(_id('retry', MATCH), 'disabled'),
          Output(_id('notice', MATCH), 'children'), Output(_id('failure-title', MATCH), 'children'),
          Output(_id('failures', MATCH), 'children'), Output(_id('failure-details', MATCH), 'style'),
          Input(_id('tick', MATCH), 'n_intervals'),
          Input(_id('retry', MATCH), 'n_clicks'))
def refresh(_ticks, _clicks):
    notice = None
    if isinstance(ctx.triggered_id, dict) and ctx.triggered_id.get('type') == 'index-retry':
        if search_index.request_retry():
            notice = '재시도를 요청했습니다. 백그라운드에서 자동으로 처리합니다.'
    state = search_index.overview()
    disabled = not state['configured'] or not (state['failed'] or state.get('ok') is False)
    return (_render(state), disabled, notice, f"실패 내역 {state['failed']:,}건", _failures(state),
            {} if state['failed'] else {'display': 'none'})
