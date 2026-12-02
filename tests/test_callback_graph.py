"""콜백끼리 서로 부르는 고리(A 가 B 를 바꾸고 B 가 다시 A 를 바꿈)는 브라우저에서 'Circular Dependencies' 오류가 되어
화면이 비어 보일 수 있다. 한 콜백 안에서 같은 값을 읽고 쓰는 것은 괜찮다."""


def _graph():
    import dash._callback as registry

    import app as app_module
    edges = {}
    # 페이지(pages/*)의 콜백은 첫 요청 때 앱으로 옮겨지므로 전역 목록까지 함께 본다
    for cb in {**registry.GLOBAL_CALLBACK_MAP, **app_module.app.callback_map}.values():
        outs = [f"{o['id']}.{o['property']}" for o in _outputs(cb)]
        for i in cb.get('inputs', []):
            cid = i['id']
            src = f"{str(sorted(cid.items())) if isinstance(cid, dict) else cid}.{i['property']}"
            for o in outs:
                if o != src:
                    edges.setdefault(src, set()).add(o)
    return edges


def _outputs(cb):
    """Output 객체(component_id·component_property) 목록 — 패턴 id 는 문자열로."""
    out = []
    outs = cb.get('output') or []
    for o in (outs if isinstance(outs, list) else [outs]):
        if getattr(o, 'allow_duplicate', False):  # 브라우저도 중복 출력은 고리 검사에서 따로 본다
            continue
        cid = o.component_id
        out.append({'id': str(sorted(cid.items())) if isinstance(cid, dict) else cid, 'property': o.component_property})
    return out


def test_no_cycles_between_callbacks():
    edges = _graph()
    seen, stack, cycles = set(), [], []

    def visit(n):
        if n in stack:
            cycles.append(stack[stack.index(n):] + [n])
            return
        if n in seen:
            return
        seen.add(n)
        stack.append(n)
        for m in edges.get(n, ()):
            visit(m)
        stack.pop()

    for n in list(edges):
        visit(n)
    assert not cycles, cycles[:3]
