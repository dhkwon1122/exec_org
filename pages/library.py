"""자료 모음·통합 검색·근거 답변·등록 관계·버전 비교를 한 화면에서 탐색한다."""
import math
import re
import time
from html import escape

import dash
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, callback, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

from components import search_index_status, ui
from components.history_form import people_options
from services import (
    auth,
    embed,
    grounded_answers,
    llm,
    material_graph,
    material_recommendations,
    materials,
    retrieval,
    store,
)

dash.register_page(__name__, path='/library', name='자료 탐색', title='업무 기록 · 자료 탐색')
KINDS = {'doc': '문서', 'inbox': '메일', 'ref': '링크·메모', 'history': '기록'}


def _scope_options(rows):
    groups = materials.collections(rows)
    unclassified = len(materials.scope_rows(rows, 'unclassified'))
    options = [{'label': f'전체 자료 · {len(rows)}', 'value': 'all'},
               {'label': f'미분류 · {unclassified}', 'value': 'unclassified'}]
    options += [{'label': f"모음 · {g['name']} ({g['count']})", 'value': 'c:' + g['id']} for g in groups]
    tasks = {t['id']: t['title'] for row in rows for t in row['tasks']}
    options += [{'label': '업무 · ' + title, 'value': f't:{ident}'} for ident, title in sorted(tasks.items(), key=lambda t: t[1])]
    return options, [{'label': g['name'], 'value': g['id']} for g in groups]


def layout(q='', scope='all', item='', version='', **_):
    options, groups = _scope_options(materials.inventory())
    if scope not in {o['value'] for o in options}:
        scope = 'all'
    return html.Div([
        ui.find_tabs('/library'),
        ui.page_head('자료 탐색', '자료 모음에서 근거를 찾고 연결 관계와 변경 내용을 확인합니다.'),
        dcc.Store(id='lib-changed', data=0), dcc.Store(id='lib-selected', data=item or None),
        dcc.Store(id='lib-version', data=version or None), dcc.Store(id='lib-results'), dcc.Store(id='lib-answer-data'),
        dbc.Row([
            dbc.Col([
                html.Div('자료 모음 · 업무별 보기', className='fw-semibold mb-2'),
                dcc.Dropdown(id='lib-scope', options=options, value=scope, clearable=False),
                html.Div([dbc.Button('새 모음', id='lib-new', color='primary', size='sm'),
                          dbc.Button('모음 편집', id='lib-edit', color='secondary', outline=True, size='sm')],
                         className='d-flex gap-2 mt-2 mb-3'),
                html.Details([html.Summary('검색 자료 준비 현황', className='composer-toggle'),
                              search_index_status.layout('library')], className='mb-3'),
                dcc.Link('문서·버전 관리', href='/references', className='small'),
            ], lg=3, className='library-rail'),
            dbc.Col([
                dbc.InputGroup([dbc.Input(id='lib-query', type='search', value=q, debounce=True,
                                         placeholder='자료 검색 또는 질문: 지난달 조직개편이 보류된 이유'),
                                dbc.Button('AI 답변', id='lib-ask', color='primary')], className='mb-1'),
                dbc.Checkbox(id='lib-auto', value=True, className='small mb-2',
                             label='검색하면 찾은 자료로 AI 답변도 만들기'),
                html.Details([html.Summary('검색 범위와 기준일', className='composer-toggle'),
                    dbc.Row([
                        dbc.Col(dcc.Dropdown(id='lib-kind', placeholder='자료 유형', clearable=True,
                                            options=[{'label': label, 'value': key} for key, label in KINDS.items()]), md=6),
                        dbc.Col(dcc.Dropdown(id='lib-person', placeholder='연결된 임원·리더', options=people_options()), md=6),
                        dbc.Col(dbc.InputGroup([dbc.InputGroupText('부터'), dbc.Input(id='lib-from', type='date')]), md=6),
                        dbc.Col(dbc.InputGroup([dbc.InputGroupText('까지'), dbc.Input(id='lib-to', type='date')]), md=6),
                        dbc.Col(dbc.InputGroup([dbc.InputGroupText('당시 기준일'), dbc.Input(id='lib-asof', type='date')]), md=5),
                        dbc.Col([dbc.Checkbox(id='lib-history', value=False, label='과거 버전도 검색'),
                                 dbc.Checkbox(id='lib-semantic', value=True, label='의미 검색'),
                                 dbc.Checkbox(id='lib-selected-only', value=False, label='답변은 선택 자료만')], md=7),
                    ], className='g-2 mt-1'),
                    html.Div('문서는 파일명 날짜를 우선하며, 없으면 메일 날짜·등록일을 사용합니다. 본문에 적힌 사건 날짜와 다를 수 있습니다.',
                             className='small text-muted mt-2'),
                ], className='mb-3'),
                html.Div(id='lib-search-note', className='small text-muted mb-2'),
                dcc.Loading(html.Div(id='lib-answer'), delay_show=300),
                html.Div([dbc.Button('도움 됨', id='lib-good', size='sm', color='link'),
                          dbc.Button('관련 없음', id='lib-bad', size='sm', color='link'),
                          html.Span(id='lib-feedback-msg', className='small text-muted')], id='lib-feedback', className='mb-3', style={'display': 'none'}),
                dbc.Row([
                    dbc.Col(dcc.Dropdown(id='lib-bulk-target', options=groups, placeholder='선택 자료를 담을 모음'), md=5),
                    dbc.Col([dbc.Button('모음에 추가', id='lib-add', size='sm', color='secondary', outline=True),
                             dbc.Button('모음에서 빼기', id='lib-remove', size='sm', color='secondary', outline=True),
                             dbc.Button('분류 추천', id='lib-suggest', size='sm', color='secondary', outline=True)],
                            md=7, className='d-flex flex-wrap align-items-center gap-2'),
                ], className='g-2 mb-2'),
                html.Div(id='lib-operation-msg', role='status', className='small text-muted mb-2'),
                dbc.Tabs(id='lib-view', active_tab='list', children=[
                    dbc.Tab(label='자료 목록', tab_id='list'), dbc.Tab(label='관계 보기', tab_id='relations'),
                    dbc.Tab(label='변경 이력', tab_id='timeline')], className='mb-3'),
                dcc.Loading(html.Div(id='lib-list'), delay_show=300),
                html.Div([dbc.Checkbox(id='lib-infer', value=False, label='내용이 유사한 자료도 표시'),
                          dcc.Graph(id='lib-network', config={'displayModeBar': False}, style={'height': '430px'}),
                          html.Div('실선: 등록된 연결 · 점선: 내용 유사(추정). 같은 업무·모음은 인과관계를 뜻하지 않습니다.',
                                   className='small text-muted')], id='lib-relations', style={'display': 'none'}),
                html.Div(id='lib-timeline', style={'display': 'none'}),
                dbc.Button('이전 버전 더 보기', id='lib-older', color='secondary', outline=True, size='sm',
                           style={'display': 'none'}, className='mb-3'),
            ], lg=6),
            dbc.Col(html.Div(id='lib-detail'), lg=3, className='context-rail'),
        ], className='g-3'),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('자료 모음')),
            dbc.ModalBody([dcc.Store(id='lib-edit-id'), dbc.Label('이름'), dbc.Input(id='lib-collection-name', maxLength=100),
                           dbc.Label('설명 · 분류 기준', className='mt-2'),
                           dbc.Textarea(id='lib-collection-description', maxLength=3000),
                           html.Div(id='lib-collection-error', className='small text-danger mt-2')]),
            dbc.ModalFooter([dbc.Button('모음 삭제', id='lib-delete', color='danger', outline=True),
                             dbc.Button('취소', id='lib-cancel', color='secondary', outline=True),
                             dbc.Button('저장', id='lib-save', color='primary')]),
        ], id='lib-collection-dialog', is_open=False),
    ])


@callback(Output('lib-scope', 'options'), Output('lib-scope', 'value'), Output('lib-bulk-target', 'options'),
          Input('lib-changed', 'data'), Input('doc-changed', 'data'), State('lib-scope', 'value'))
def scopes(_changed, _docs, current):
    options, groups = _scope_options(materials.inventory())
    return options, current if current in {o['value'] for o in options} else 'all', groups


@callback(Output('lib-collection-dialog', 'is_open'), Output('lib-collection-name', 'value'),
          Output('lib-collection-description', 'value'), Output('lib-edit-id', 'data'),
          Output('lib-changed', 'data'), Output('lib-collection-error', 'children'),
          Input('lib-new', 'n_clicks'), Input('lib-edit', 'n_clicks'), Input('lib-cancel', 'n_clicks'),
          Input('lib-save', 'n_clicks'), Input('lib-delete', 'n_clicks'),
          State('lib-scope', 'value'), State('lib-collection-name', 'value'),
          State('lib-collection-description', 'value'), State('lib-edit-id', 'data'), prevent_initial_call=True)
def edit_collection(_new, _edit, _cancel, _save, _delete, scope, name, description, ident):
    action = ctx.triggered_id
    if action == 'lib-new':
        return True, '', '', None, no_update, ''
    if action == 'lib-cancel':
        return False, no_update, no_update, ident, no_update, ''
    if action == 'lib-edit':
        group = next((g for g in materials.collections() if scope == 'c:' + g['id']), None)
        if not group:
            return True, '', '', None, no_update, '편집할 자료 모음을 먼저 선택하세요.'
        return True, group['name'], group['description'], group['id'], no_update, ''
    try:
        if action == 'lib-save':
            ident = materials.save_collection(name, description, ident, auth.current_name())
        elif action == 'lib-delete':
            if not ident:
                raise ValueError('삭제할 자료 모음을 먼저 선택하세요. 원본 자료는 삭제되지 않습니다.')
            materials.delete_collection(ident)
        return False, no_update, no_update, None, time.time_ns(), ''
    except ValueError as error:
        return True, name, description, ident, no_update, str(error)


@callback(Output('lib-changed', 'data', allow_duplicate=True), Output('lib-operation-msg', 'children'),
          Input('lib-add', 'n_clicks'), Input('lib-remove', 'n_clicks'), Input('lib-suggest', 'n_clicks'),
          State({'type': 'lib-pick', 'id': ALL}, 'value'), State({'type': 'lib-pick', 'id': ALL}, 'id'),
          State('lib-bulk-target', 'value'), prevent_initial_call=True,
          running=[(Output('lib-suggest', 'disabled'), True, False)])
def bulk(_add, _remove, _suggest, values, ids, collection):
    selected = [ident['id'] for value, ident in zip(values, ids) if value]
    if not selected:
        return no_update, '자료 목록에서 처리할 자료를 선택하세요.'
    try:
        if ctx.triggered_id == 'lib-suggest':
            count = material_recommendations.suggest(selected, auth.current_name())
            return time.time_ns(), f'분류 추천 {count}건을 준비했습니다. 자료를 열어 확정하거나 거절하세요.'
        if not collection:
            raise ValueError('대상 자료 모음을 선택하세요.')
        materials.assign(collection, selected, 'accepted' if ctx.triggered_id == 'lib-add' else 'rejected',
                         by=auth.current_name())
        return time.time_ns(), f'자료 {len(selected)}건의 모음 소속을 반영했습니다.'
    except (ValueError, llm.LLMError, embed.EmbedError) as error:
        return no_update, str(error)


@callback(Output('lib-changed', 'data', allow_duplicate=True), Output('lib-operation-msg', 'children', allow_duplicate=True),
          Input({'type': 'lib-classify', 'action': ALL, 'collection': ALL, 'material': ALL}, 'n_clicks'),
          prevent_initial_call=True)
def classify(clicks):
    ident = ctx.triggered_id
    if not isinstance(ident, dict) or not any(clicks or []):
        raise PreventUpdate
    try:
        materials.assign(ident['collection'], [ident['material']],
                         'accepted' if ident['action'] == 'accept' else 'rejected', by=auth.current_name())
        return time.time_ns(), '분류를 반영했습니다.'
    except ValueError as error:
        return no_update, str(error)


@callback(Output('lib-results', 'data'), Output('lib-search-note', 'children'),
          Input('lib-query', 'value'), Input('lib-scope', 'value'), Input('lib-kind', 'value'),
          Input('lib-from', 'value'), Input('lib-to', 'value'), Input('lib-asof', 'value'),
          Input('lib-history', 'value'), Input('lib-person', 'value'), Input('lib-semantic', 'value'),
          Input('lib-changed', 'data'), Input('doc-changed', 'data'))
def search(query, scope, kind, start, end, asof, history, person, semantic, *_):
    try:
        result = retrieval.search(query or '', scope or 'all', asof or '', bool(history), start or '', end or '',
                                  kind or '', person, semantic=bool(semantic), limit=60)
        rows = [{'id': h['material']['id'], 'reasons': h['reasons'],
                 'snippet': h['evidence'][0]['text'][:200] if h['evidence'] else '',
                 'version_uid': h['evidence'][0]['version_uid'] if h['evidence'] else h.get('display_version', h['material']['latest'])['uid']}
                for h in result['items']]
        note = f"{'검색 후보' if query else '자료'} {result['total']}건" + (' · 상위 60건 표시, 범위를 좁히면 더 찾을 수 있습니다.' if result['total'] > 60 else '')
        if result['plan']['inferred']:
            note += f" · 해석한 기간: {result['plan']['date_from']} ~ {result['plan']['date_to']}"
        if result['notices']:
            note += ' · ' + ' '.join(result['notices'])
        return {'items': rows, 'scope': scope or 'all'}, note
    except ValueError as error:
        return {'items': [], 'scope': scope or 'all'}, str(error)


@callback(Output('lib-selected', 'data'), Output('lib-scope', 'value', allow_duplicate=True),
          Output('lib-version', 'data', allow_duplicate=True),
          Input({'type': 'lib-open', 'id': ALL}, 'n_clicks'), Input('lib-network', 'clickData'),
          Input({'type': 'lib-src-open', 'id': ALL, 'src': ALL}, 'n_clicks'),
          State('lib-scope', 'value'), prevent_initial_call=True)
def select_material(clicks, graph, source_clicks, scope):
    ident = ctx.triggered_id
    if ident == 'lib-network':
        if not graph or not graph.get('points'):
            raise PreventUpdate
        selected = graph['points'][0].get('customdata')
        if not selected:
            raise PreventUpdate
        if selected.startswith('task:'):
            return None, 't:' + selected[5:], None
    elif isinstance(ident, dict) and (any(clicks or []) if ident['type'] == 'lib-open' else any(source_clicks or [])):
        selected = ident['id']
    else:
        raise PreventUpdate
    rows = materials.inventory()
    material = materials.visible(selected, rows)
    if not material:
        raise PreventUpdate
    within = {m['id'] for m in materials.scope_rows(rows, scope)}
    return material['id'], no_update if material['id'] in within else 'all', None


@callback(Output('lib-version', 'data'), Input({'type': 'lib-version', 'uid': ALL}, 'n_clicks'), prevent_initial_call=True)
def select_version(clicks):
    if not isinstance(ctx.triggered_id, dict) or not any(clicks or []):
        raise PreventUpdate
    return ctx.triggered_id['uid']


def _table(items, by_id):
    rows = []
    for hit in items:
        material = by_id.get(hit['id'])
        if not material:
            continue
        v = next((v for v in material['versions'] if v['uid'] == hit['version_uid']), material['latest'])
        rows.append(html.Tr([
            html.Td(dbc.Checkbox(id={'type': 'lib-pick', 'id': material['id']}, value=False,
                                 label=html.Span(material['title'] + ' 선택', className='visually-hidden'))),
            html.Td([dbc.Button(material['title'], id={'type': 'lib-open', 'id': material['id']},
                                color='link', className='p-0 text-start text-break'),
                     html.Div(hit['snippet'], className='small text-muted library-snippet') if hit['snippet'] else None,
                     html.Div(' · '.join(hit['reasons']), className='small text-muted')]),
            html.Td(KINDS[material['kind']], className='small text-nowrap'),
            html.Td([v['content_date'], html.Div(f"{v['version']}판", className='small text-muted')], className='small text-nowrap'),
        ]))
    return dbc.Table([html.Thead(html.Tr([html.Th('', style={'width': '32px'}), html.Th('자료'),
                      html.Th('유형'), html.Th('기준일 · 버전')])), html.Tbody(rows)], responsive=True, hover=True,
                     className='library-table') if rows else dbc.Alert('현재 범위에서 자료를 찾지 못했습니다. 검색 범위를 바꿔 보세요.', color='light')


def _detail(material, uid, all_rows=None):
    if not material:
        return html.Div('자료를 선택하면 본문과 분류 근거를 확인할 수 있습니다.', className='small text-muted')
    if uid and uid not in {v['uid'] for v in material['versions']}:
        return dbc.Alert(['지정한 버전을 찾지 못했습니다. 삭제되었거나 이력에서 제외됐을 수 있습니다.',
                          dcc.Link('현재 자료 보기', href=material['href'], className='d-block mt-2')], color='light')
    version = next((v for v in material['versions'] if v['uid'] == uid), material['latest'])
    raw = materials.raw_text(version)
    groups = materials.collections(all_rows)
    memberships = materials.membership_map()
    assigned = [g['name'] for g in groups if memberships.get((g['id'], material['id']), {}).get('state') == 'accepted']
    suggestions = []
    for group in groups:
        membership = memberships.get((group['id'], material['id']), {})
        if membership.get('state') != 'suggested':
            continue
        identity = {'type': 'lib-classify', 'collection': group['id'], 'material': material['id']}
        suggestions.append(html.Div([html.Div(group['name'], className='fw-semibold'), html.Div(membership['reason']),
            dbc.Button('확정', id={**identity, 'action': 'accept'}, size='sm', color='primary', className='me-2 mt-1'),
            dbc.Button('거절', id={**identity, 'action': 'reject'}, size='sm', color='secondary', outline=True, className='mt-1')],
            className='small mb-3'))
    is_latest = version['uid'] == material['latest']['uid']
    reference = store.get_reference(version['item_id']) if version['kind'] == 'ref' and version.get('ref_kind') == 'link' else None
    return dbc.Card(dbc.CardBody([
        html.Div('선택한 자료', className='small text-muted'), html.H6(material['title'], className='mt-1 text-break'),
        dbc.Badge(f"{'최신' if is_latest else '과거'} {version['version']}판", color='info' if is_latest else 'warning',
                  text_color='dark'),
        html.Div(f"{version['content_date']} · {version['basis']}", className='small text-muted mt-2'),
        html.A('원본 열기', href=version['href'], target='_blank', rel='noopener noreferrer', className='small')
        if version['href'] else ui.ref_target(reference) if reference else None,
        dcc.Link('이 버전 직접 링크', href=material['href'] + '&version=' + version['uid'], className='small d-block'),
        html.Div('포함된 모음', className='small fw-semibold mt-3'),
        html.Div(' · '.join(assigned) or '미분류', className='small text-muted'),
        html.Details([html.Summary('분류 근거', className='composer-toggle'),
                      *[html.Div([html.Span(g['name'] + ': ', className='fw-semibold'),
                                  memberships[g['id'], material['id']]['reason'] or '사용자가 확정한 분류'],
                                 className='small mt-1') for g in groups
                        if memberships.get((g['id'], material['id']), {}).get('state') == 'accepted']],
                     className='mt-2') if assigned else None,
        html.Div([html.Div('연결 업무', className='small fw-semibold mt-3'),
                  *[dcc.Link(t['title'], href=f"/task/{t['id']}", className='small d-block') for t in material['tasks']]]),
        html.Div([html.Div('분류 추천', className='small fw-semibold mt-3'), *suggestions]) if suggestions else None,
        html.Details([html.Summary('원문 본문', className='composer-toggle'),
                      html.Pre(raw[:12000] or '본문을 아직 읽지 못했습니다.', className='library-source small'),
                      html.Small('본문 앞 12,000자 표시 · 전체 내용은 원본에서 확인하세요.') if len(raw) > 12000 else None],
                     open=False, className='mt-3'),
    ]))


def _figure(graph):
    fig = go.Figure()
    nodes = graph['nodes']
    if not nodes:
        return fig
    center = next(n for n in nodes if n.get('center'))
    others = [n for n in nodes if not n.get('center')]
    positions = {center['id']: (0, 0)}
    relationships = {edge['target']: edge['label'] for edge in graph['edges']}
    for i, node in enumerate(others):
        angle = math.pi * 2 * i / max(1, len(others))
        positions[node['id']] = (math.cos(angle), math.sin(angle))
    for inferred in (False, True):
        x, y, labels = [], [], []
        for edge in graph['edges']:
            if edge['inferred'] == inferred:
                a, b = positions[edge['source']], positions[edge['target']]
                x.extend([a[0], b[0], None]); y.extend([a[1], b[1], None])
                labels.extend([edge['label'], edge['label'], None])
        if x:
            fig.add_trace(go.Scatter(x=x, y=y, mode='lines', text=labels, hoverinfo='text',
                line={'width': 1.3, 'color': '#8d99ae', 'dash': 'dot' if inferred else 'solid'},
                name='내용 유사 · 추정' if inferred else '등록된 연결'))
    fig.add_trace(go.Scatter(x=[positions[n['id']][0] for n in nodes], y=[positions[n['id']][1] for n in nodes],
        mode='markers+text', text=[escape(n['title'][:10] + ('…' if len(n['title']) > 10 else '')) for n in nodes],
        textposition='bottom center', customdata=[n['id'] for n in nodes],
        hovertext=[escape(n['title']) + ('<br>' + escape(relationships[n['id']]) if n['id'] in relationships else '') for n in nodes],
        hoverinfo='text', marker={'size': [22 if n.get('center') else 14 for n in nodes],
                                 'color': ['#3b63d9' if n.get('center') else '#a7b3c8' for n in nodes],
                                 'symbol': ['square' if n['type'] == 'task' else 'circle' for n in nodes]},
        name='자료 · 업무', showlegend=False))
    fig.update_layout(margin={'l': 45, 'r': 45, 't': 30, 'b': 45}, height=430, paper_bgcolor='rgba(0,0,0,0)',
                      plot_bgcolor='rgba(0,0,0,0)', font={'family': 'Pretendard, sans-serif', 'size': 12},
                      xaxis={'visible': False, 'range': [-1.4, 1.4]}, yaxis={'visible': False, 'range': [-1.35, 1.35]},
                      legend={'orientation': 'h'}, clickmode='event+select', uirevision=center['id'])
    return fig


def _timeline(material, limit=20):
    if not material:
        return None
    versions = material['versions']
    items = []
    for i, version in reversed(list(enumerate(versions))[-limit:]):
        diff = materials.difference(versions[i-1], version) if i else None
        items.append(dbc.Card(dbc.CardBody([
            dbc.Button(f"{version['content_date']} · {version['version']}판 · {version['title']}",
                       id={'type': 'lib-version', 'uid': version['uid']}, color='link', className='p-0 text-start text-break'),
            html.Div(version['changes'] if version.get('changes') else '', className='small mt-1'),
            html.Details([html.Summary('앞 버전과 원문 비교', className='composer-toggle'),
                          html.Pre(diff['text'] or '표시할 텍스트 변경이 없습니다.', className='library-diff small'),
                          html.Small('긴 본문은 앞 30,000자·변경 300행까지 비교합니다.') if diff['truncated'] else None],
                         className='mt-2') if diff else None,
        ]), className='mb-2'))
    return html.Div([html.Div(material['title'], className='fw-semibold mb-2'),
                     html.Div(f'최근 {min(limit, len(versions))} / 전체 {len(versions)}개 원본', className='small text-muted mb-2'), *items])


@callback(Output('lib-list', 'children'), Input('lib-results', 'data'))
def render_list(result):
    rows = materials.inventory()
    return _table((result or {}).get('items', []), {m['id']: m for m in rows})


@callback(Output('lib-list', 'style'), Output('lib-detail', 'children'),
          Output('lib-network', 'figure'), Output('lib-relations', 'style'),
          Output('lib-timeline', 'children'), Output('lib-timeline', 'style'), Output('lib-older', 'style'),
          Input('lib-results', 'data'), Input('lib-selected', 'data'), Input('lib-version', 'data'),
          Input('lib-view', 'active_tab'), Input('lib-infer', 'value'), Input('lib-older', 'n_clicks'))
def render(result, selected, uid, view, infer, older=None):
    rows = materials.inventory()
    by_id = {m['id']: m for m in rows}
    hits = (result or {}).get('items', [])
    scope = (result or {}).get('scope', 'all')
    try:
        in_scope = {m['id'] for m in materials.scope_rows(rows, scope)}
    except ValueError as error:
        return ({'display': 'none'}, dbc.Alert(str(error), color='light'), go.Figure(), {'display': 'none'},
                None, {'display': 'none'}, {'display': 'none'})
    material = materials.visible(selected, rows) if selected else None
    explicit_selection = material and material['id'] in in_scope
    if not material or material['id'] not in in_scope:
        material = next((by_id[h['id']] for h in hits if h['id'] in by_id), None)
    selected_hit = next((h for h in hits if material and h['id'] == material['id']), {})
    if not uid or not explicit_selection and (not material or uid not in {v['uid'] for v in material['versions']}):
        uid = selected_hit.get('version_uid')
    graph = material_graph.neighborhood(material['id'], rows, infer) if material and view == 'relations' else {'nodes': [], 'edges': []}
    limit = 20 * (1 + (older or 0))
    return ({} if view == 'list' else {'display': 'none'}, _detail(material, uid, rows),
            _figure(graph), {} if view == 'relations' else {'display': 'none'},
            _timeline(material, limit) if view == 'timeline' else None, {} if view == 'timeline' else {'display': 'none'},
            {} if view == 'timeline' and material and len(material['versions']) > limit else {'display': 'none'})


@callback(Output('lib-answer-data', 'data'), Input('lib-ask', 'n_clicks'), Input('lib-query', 'value'),
          Input('lib-scope', 'value'), Input('lib-asof', 'value'), Input('lib-history', 'value'),
          State('lib-from', 'value'), State('lib-to', 'value'), State('lib-kind', 'value'),
          State('lib-person', 'value'), State('lib-semantic', 'value'), State('lib-selected-only', 'value'),
          State('lib-selected', 'data'), State('lib-auto', 'value'), prevent_initial_call=True,
          running=[(Output('lib-ask', 'disabled'), True, False)])
def ask(_click, query, scope, asof, history, start, end, kind, person, semantic, selected_only, selected, auto):
    # 검색어를 입력(Enter)하면 찾은 자료로 바로 답한다. 범위·기준일만 바꾼 경우엔 이전 답을 지운다.
    automatic = ctx.triggered_id == 'lib-query' and auto and (query or '').strip() and llm.is_configured()
    if ctx.triggered_id != 'lib-ask' and not automatic:
        return None
    try:
        if selected_only and not selected:
            raise ValueError('자료 목록에서 답변할 자료를 먼저 선택하세요.')
        return grounded_answers.answer(query or '', scope or 'all', selected if selected_only else None,
            as_of=asof or '', include_history=bool(history), date_from=start or '', date_to=end or '',
            kind=kind or '', person_id=person, semantic=bool(semantic))
    except (ValueError, llm.LLMError) as error:
        return {'claims': [], 'sources': [], 'notice': str(error), 'query': query or '', 'scope': scope or 'all'}


def _cite_text(text):
    """'…했다 [S1]' 의 근거 번호를 눈에 띄는 배지로 바꾼다."""
    parts = []
    for i, piece in enumerate(re.split(r'\[(S\d+)\]', text or '')):
        if i % 2:
            parts.append(html.Span(piece, className='badge text-bg-light border ms-1 text-decoration-none'))
        elif piece:
            parts.append(piece)
    return parts


def _source_card(e, cited):
    used = e['id'] in cited
    meta = [f"검색 {e['rank']}위" if e.get('rank') else None,
            f"관련도 {e['relevance']:.2f}" if isinstance(e.get('relevance'), (int, float)) else None,
            f"{e['date']} · {e['version']}판"]
    return html.Details([
        html.Summary([dbc.Badge(e['id'], color='primary' if used else 'secondary', className='me-2'),
                      html.Span(e['title'], className='fw-semibold' if used else ''),
                      html.Span(' · '.join(m for m in meta if m), className='small text-muted ms-2'),
                      dbc.Badge('답변 근거' if used else '답변에 안 씀', color='success' if used else 'light',
                                text_color=None if used else 'secondary', className='ms-2')]),
        dbc.Button('이 자료 열기', id={'type': 'lib-src-open', 'id': e['material_id'], 'src': e['id']},
                   color='link', size='sm', className='p-0 me-3'),
        dcc.Link(e['location'], href=e['page_href'], className='small'),
        html.Div('인용·전달된 메일을 포함할 수 있습니다. 본문의 실제 시점을 확인하세요.', className='small text-muted')
        if e.get('quoted') else None,
        html.Pre(e['text'], className='library-source small')], className='mt-2')


@callback(Output('lib-answer', 'children'), Output('lib-feedback', 'style'), Input('lib-answer-data', 'data'))
def answer_view(answer):
    if not answer:
        return None, {'display': 'none'}
    sources = answer.get('sources', [])
    cited = set(answer.get('cited') or [c['source'] for claim in answer.get('claims', []) for c in claim['citations']])
    claims = [html.Li([html.Div([claim['text'], *[html.Span(c['source'],
                       className='badge text-bg-light border ms-1 text-decoration-none') for c in claim['citations']]]),
                       *[html.Div(['“', cite['quote'], '”', html.Span(f" — {cite['source']}", className='fw-semibold')],
                                  className='small text-muted') for cite in claim['citations']]],
                      className='mb-2') for claim in answer.get('claims', [])]
    used, unused = [e for e in sources if e['id'] in cited], [e for e in sources if e['id'] not in cited]
    found = (f"검색 후보 {answer['searched']}건 중 상위 자료 {len({e['material_id'] for e in sources})}건을 AI가 읽고"
             f" {len({e['material_id'] for e in used})}건을 근거로 답했습니다."
             + (' 관련도는 재순위(RERANK) 점수입니다.' if answer.get('reranked') else '')) if 'searched' in answer else ''
    title = '원본 표 계산 결과' if answer.get('mode') == 'calculated' else 'AI 답변' if answer.get('mode') == 'answered' else '찾은 근거'
    return dbc.Card(dbc.CardBody([
        html.H6(title, className='mb-1'),
        html.Div(answer.get('query', ''), className='small text-muted mb-2'),
        dbc.Alert(answer['notice'], color='warning' if answer.get('mode') == 'evidence_only' else 'light',
                  className='small') if answer.get('notice') else None,
        html.P(_cite_text(answer['answer']), className='mb-2 fs-6') if answer.get('answer') else None,
        html.Details([html.Summary(f"확인한 사실 {len(claims)}개 · 원문 인용", className='composer-toggle'),
                      html.Ul(claims, className='ps-3 mt-2')], open=not answer.get('answer')) if claims else None,
        html.Div(answer.get('limitations', ''), className='small text-muted mt-2') if answer.get('limitations') else None,
        html.Hr(className='my-2') if sources else None,
        html.Div(found, className='small text-muted') if found else None,
        *[_source_card(e, cited) for e in used + unused],
    ]), className='mb-3 border-primary'), {} if sources else {'display': 'none'}


@callback(Output('lib-feedback-msg', 'children'), Input('lib-good', 'n_clicks'), Input('lib-bad', 'n_clicks'),
          State('lib-answer-data', 'data'), prevent_initial_call=True)
def feedback(_good, _bad, answer):
    if not answer:
        raise PreventUpdate
    try:
        grounded_answers.feedback(answer['query'], answer['scope'], [e['material_id'] for e in answer['sources']],
                                  ctx.triggered_id == 'lib-good', auth.current_name())
        return '평가를 저장했습니다.'
    except ValueError as error:
        return str(error)
