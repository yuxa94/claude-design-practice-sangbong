#!/usr/bin/env python3
"""Cadcraft_작도 — 계획설계(plan.json) 1개 층을 CADCraft 평면도로 작도

표현 기준: 참고 도면 r59-unit-detail 의 방식 (벽 합집합 외곽선+해치 / 문·창 규격 태그 / 타일 / 위생·주방기구 / 박스 실명 / 다단 치수)
usage:
  plan_to_cad.py --plan plan.json --floor 2F --scale 100 [--out out.dxf] [--furniture] [--sheet A1] [--no-layout]
  --scale   축척 분모(사용자가 지정). 모든 문자·태그·치수 크기는 '지면 mm × 축척' 으로 계산
  --furniture  가구·마감선도 그림(기본: 위생·주방기구와 타일만)
산출물: <out>.dxf (모델 공간 1:1 mm + 배치 시트 + 뷰포트) 와 <out>.pdf
"""
import argparse, json, math, os, subprocess, sys
from shapely.geometry import Polygon as ShPoly
from shapely.ops import unary_union

ap = argparse.ArgumentParser()
ap.add_argument('--plan', required=True); ap.add_argument('--floor', default='2F'); ap.add_argument('--scale', type=int, required=True)
ap.add_argument('--out'); ap.add_argument('--furniture', action='store_true'); ap.add_argument('--sheet', default='A1'); ap.add_argument('--no-layout', action='store_true')
ap.add_argument('--title', default=None); ap.add_argument('--project', default=None)
A = ap.parse_args()
CLI = os.environ.get('CADCRAFT_CLI') or os.path.expanduser('~/.local/bin/cadcraft-cli')   # 다른 위치면 CADCRAFT_CLI 환경변수
FID = A.floor; SC = A.scale; K = SC / 100.0      # K: 1/100 기준 대비 크기 배율
plan = json.load(open(A.plan))
f = [x for x in plan['floors'] if x['id'] == FID][0]
OUT = A.out or os.path.splitext(A.plan)[0] + '_%s_1-%d.dxf' % (FID, SC)
PROJECT = A.project or (plan.get('project') or {}).get('name') or ''
M = 1000.0
T_ROOM, T_WET, T_TAG, T_TITLE = 250 * K, 270 * K, 130 * K, 500 * K   # 1/100 기준 문자 높이를 축척 배율로 환산(mm)

LAYERS = [  # 이름, ACI색, 선두께, 선종류
    ('A-WALL', 3, 0.35, None), ('A-HAT', 8, 0.05, None), ('A-FIN', 8, 0.05, None), ('A-TILE', 8, 0.05, None),
    ('A-DOOR', 7, 0.18, None), ('A-WIND1', 4, 0.18, None),
    ('F-TOILET', 6, 0.13, None), ('F-KIT', 6, 0.13, None), ('B84-FURN', 8, 0.09, None),
    ('A-STAIR', 2, 0.13, None), ('A-ELEV', 6, 0.13, None), ('A-PARK', 8, 0.13, None), ('A-FLOR-IDEN', 7, 0.13, None),
    ('B84-TEXT', 7, 0.13, None), ('B84-DIMS', 4, 0.13, None), ('B84-NOTE', 4, 0.13, None),
    ('SHEET-TITLE', 7, 0.35, None), ('A-SITE', 1, 0.25, 'DASHDOT'), ('B84-OUTLINE', 8, 0.09, 'DASHED'),
]
FIXT_LAYER = {'shower': 'F-TOILET', 'toilet': 'F-TOILET', 'basin': 'F-TOILET', 'counter': 'F-KIT', 'fridge': 'F-KIT', 'washer': 'F-KIT'}
WET = ('욕실', '발코니', '현관', '화장실')


def P(x, y): return [round(x * M, 1), round(y * M, 1)]


def center(r): return (r['x'] + r['w'] / 2, r['y'] + r['h'] / 2)


def tw(text, h):  # 글자 폭 추정
    return sum(h * (1.0 if ord(c) > 127 else 0.62) for c in text)


cmds = []
by = {}
atoms = []
wall_polys = []


def add(layer, cmd, params): by.setdefault(layer, []).append((cmd, params))


rooms = {r['id']: r for r in f['rooms']}
ops_by_wall = {}
for o in f['openings']: ops_by_wall.setdefault(o['wall'], []).append(o)


def tag(layer_pt, label, size_txt):
    """원형 태그: 위 줄 규격, 아래 줄 기호"""
    x, y = layer_pt
    add('B84-DIMS', 'circle', {'center': [x, y], 'radius': round(330 * K, 1)})
    add('B84-DIMS', 'text', {'at': [x, y + 70 * K], 'text': size_txt, 'height': T_TAG, 'justify': 'MC'})
    add('B84-DIMS', 'text', {'at': [x, y - 130 * K], 'text': label, 'height': T_TAG, 'justify': 'MC'})


def door_code(o):
    t = o.get('type', '')
    if '방화' in t or '현관' in t: return 'FSD'
    if '미닫이' in t or '수납' in t: return 'SD'
    return 'WD'


# ---------------- 벽 + 개구부
for w in f['walls']:
    ax, ay = w['a']; bx, by_ = w['b']
    L = math.hypot(bx - ax, by_ - ay)
    if L < 1e-6: continue
    ux, uy = (bx - ax) / L, (by_ - ay) / L
    nx, ny = -uy, ux
    t = w['t']; h = t / 2
    gaps = []
    for o in ops_by_wall.get(w['id'], []):
        s = max(0.0, o['at'] - o['w'] / 2); e = min(L, o['at'] + o['w'] / 2)
        if e - s > 0.05: gaps.append((s, e, o))
    gaps.sort(key=lambda g: g[0])
    pieces = []; cur = 0.0
    for s, e, o in gaps:
        if s - cur > 0.01: pieces.append((cur, s))
        cur = max(cur, e)
    if L - cur > 0.01: pieces.append((cur, L))
    for s, e in pieces:
        s2 = s - (h if s <= 0.001 else 0); e2 = e + (h if e >= L - 0.001 else 0)
        q = [(ax + ux * s2 + nx * h, ay + uy * s2 + ny * h), (ax + ux * e2 + nx * h, ay + uy * e2 + ny * h),
             (ax + ux * e2 - nx * h, ay + uy * e2 - ny * h), (ax + ux * s2 - nx * h, ay + uy * s2 - ny * h)]
        wall_polys.append(ShPoly(q))
    for s, e, o in gaps:
        p1 = (ax + ux * s, ay + uy * s); p2 = (ax + ux * e, ay + uy * e)
        mid = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
        sz = '%gx%g' % (round(o['w'] * 10, 1), round(o['h'] * 10, 1))
        if o['kind'] == 'window':
            for q in (p1, p2):
                add('A-WIND1', 'line', {'points': [P(q[0] - nx * h, q[1] - ny * h), P(q[0] + nx * h, q[1] + ny * h)]})
            for k in (-h, -h / 3, h / 3, h):
                add('A-WIND1', 'line', {'points': [P(p1[0] + nx * k, p1[1] + ny * k), P(p2[0] + nx * k, p2[1] + ny * k)]})
            # 태그는 건물 바깥쪽(방이 없는 쪽)
            ra, rb = (w.get('rooms') or [None, None])[:2]
            sg = 1 if (ra is None) else -1   # rooms[0]=a→b 왼쪽(n) 방, None이면 바깥이 n쪽
            code = 'PD' if '바닥까지' in o['type'] else 'PW'
            tag(P(mid[0] + nx * sg * 0.9 * K, mid[1] + ny * sg * 0.9 * K), code, sz)
            continue
        for q in (p1, p2):
            add('A-DOOR', 'line', {'points': [P(q[0] - nx * h, q[1] - ny * h), P(q[0] + nx * h, q[1] + ny * h)]})
        typ = o.get('type', '')
        if '승강기' in typ:
            add('A-DOOR', 'line', {'points': [P(*p1), P(*p2)]}); continue
        if o.get('sliding') or '미닫이' in typ:
            for k in (-h / 3, h / 3):
                add('A-DOOR', 'line', {'points': [P(p1[0] + nx * k, p1[1] + ny * k), P(p1[0] + ux * (e - s) * .55 + nx * k, p1[1] + uy * (e - s) * .55 + ny * k)]})
            continue
        sg = 1
        r = rooms.get(o.get('swingTo'))
        if r:
            cx, cy = center(r); sg = 1 if ((cx - mid[0]) * nx + (cy - mid[1]) * ny) >= 0 else -1
        leaves = int(o.get('leaves') or 1)
        halves = [(p1, mid)] if leaves == 1 else [(p1, mid), (p2, mid)]
        for hp, tp in halves:
            wl = math.hypot(tp[0] - hp[0], tp[1] - hp[1]); du = ((tp[0] - hp[0]) / wl, (tp[1] - hp[1]) / wl)
            tip = (hp[0] + nx * sg * wl, hp[1] + ny * sg * wl)
            # 문짝: 두께 40mm 의 얇은 사각형
            tt = 0.02
            lf = [(hp[0] - du[0] * 0, hp[1] - du[1] * 0), tip]
            add('A-DOOR', 'pline', {'vertices': [P(hp[0] - du[0] * tt, hp[1] - du[1] * tt), P(tip[0] - du[0] * tt, tip[1] - du[1] * tt),
                                                  P(tip[0] + du[0] * tt, tip[1] + du[1] * tt), P(hp[0] + du[0] * tt, hp[1] + du[1] * tt)], 'closed': True})
            a0 = math.degrees(math.atan2(du[1], du[0])); a1 = math.degrees(math.atan2(ny * sg, nx * sg))
            d = (a1 - a0 + 540) % 360 - 180
            st, en = (a0, a1) if d > 0 else (a1, a0)
            add('A-DOOR', 'arc', {'center': P(*hp), 'radius': round(wl * M, 1), 'start': round(st % 360, 3), 'end': round(en % 360, 3)})
        if 'ㅡ' not in typ and not ('승강기' in typ) and (o.get('unit') or door_code(o) == 'FSD'):
            tag(P(mid[0] + nx * sg * 0.55 * K, mid[1] + ny * sg * 0.55 * K), door_code(o), sz)

# ---------------- 벽 병합: 모든 벽 조각의 합집합 -> 겹치는 조인트 없는 하나의 외곽선 + 해치 (참고 도면 방식)
merged = unary_union([p.buffer(0.002, join_style=2) for p in wall_polys]).buffer(-0.002, join_style=2)
geoms = list(merged.geoms) if hasattr(merged, 'geoms') else [merged]
wall_units = []
for g in geoms:
    if g.is_empty or g.area < 0.005: continue
    g = g.simplify(0.001)
    u = [('layer.current', {'name': 'A-WALL'}), ('pline', {'vertices': [P(*c) for c in list(g.exterior.coords)[:-1]], 'closed': True})]
    for h in g.interiors:
        u.append(('pline', {'vertices': [P(*c) for c in list(h.coords)[:-1]], 'closed': True}))
    rp = g.representative_point()
    u += [('layer.current', {'name': 'A-HAT'}), ('hatch', {'points': [P(rp.x, rp.y)], 'pattern': 'ANSI31', 'scale': round(22 * K, 1)})]
    wall_units.append(u)

# ---------------- 타일(욕실·발코니·현관) + 마감선
for r in f['rooms']:
    if r.get('kind') == 'unitroom' and r['name'] in WET:
        i = 0.1
        atoms.append([('layer.current', {'name': 'A-TILE'}),
                      ('pline', {'vertices': [P(r['x'] + i, r['y'] + i), P(r['x'] + r['w'] - i, r['y'] + i), P(r['x'] + r['w'] - i, r['y'] + r['h'] - i), P(r['x'] + i, r['y'] + r['h'] - i)], 'closed': True}),
                      ('hatch', {'handles': ['{last}'], 'pattern': 'NET', 'scale': 300})])
    if r.get('kind') == 'unitroom' and A.furniture:      # 마감선은 옵션
        i = 0.1
        add('A-FIN', 'pline', {'vertices': [P(r['x'] + i, r['y'] + i), P(r['x'] + r['w'] - i, r['y'] + i), P(r['x'] + r['w'] - i, r['y'] + r['h'] - i), P(r['x'] + i, r['y'] + r['h'] - i)], 'closed': True})

# ---------------- 계단·승강기
for st in f['stairs']:
    for k in ('flights', 'landings'):
        for q in st.get(k, []):
            add('A-STAIR', 'pline', {'vertices': [P(q['x'], q['y']), P(q['x'] + q['w'], q['y']), P(q['x'] + q['w'], q['y'] + q['h']), P(q['x'], q['y'] + q['h'])], 'closed': True})
    for q in st.get('flights', []):
        n = max(1, int(q.get('risers', 1)))
        for i in range(1, n):
            if q['h'] >= q['w']:
                yy = q['y'] + q['h'] * i / n; add('A-STAIR', 'line', {'points': [P(q['x'], yy), P(q['x'] + q['w'], yy)]})
            else:
                xx = q['x'] + q['w'] * i / n; add('A-STAIR', 'line', {'points': [P(xx, q['y']), P(xx, q['y'] + q['h'])]})
for st in f['stairs']:
    fl = (st.get('flights') or [None])[0]
    if not fl: continue
    cxs = fl['x'] + fl['w'] / 2; cys = fl['y'] + fl['h'] / 2
    along_y = fl['h'] >= fl['w']
    d = 1 if (st.get('upSign') or 1) > 0 else -1
    p0 = (cxs, fl['y'] + (0.15 if d > 0 else 0.85) * fl['h']) if along_y else (fl['x'] + (0.15 if d > 0 else 0.85) * fl['w'], cys)
    p1 = (cxs, fl['y'] + (0.85 if d > 0 else 0.15) * fl['h']) if along_y else (fl['x'] + (0.85 if d > 0 else 0.15) * fl['w'], cys)
    add('A-STAIR', 'line', {'points': [P(*p0), P(*p1)]})
    ah = 0.18 * K; dx, dy = (p1[0] - p0[0], p1[1] - p0[1]); L0 = math.hypot(dx, dy) or 1; ux_, uy_ = dx / L0, dy / L0
    add('A-STAIR', 'line', {'points': [P(p1[0] - ux_ * ah - uy_ * ah / 2, p1[1] - uy_ * ah + ux_ * ah / 2), P(*p1), P(p1[0] - ux_ * ah + uy_ * ah / 2, p1[1] - uy_ * ah - ux_ * ah / 2)]})
    add('A-STAIR', 'text', {'at': P(*p0), 'text': 'UP', 'height': 150 * K, 'justify': 'MC'})
for sp in f.get('stalls') or []:
    if not isinstance(sp, dict) or not all(k in sp for k in ('x', 'y', 'w', 'h')): continue
    add('A-PARK', 'pline', {'vertices': [P(sp['x'], sp['y']), P(sp['x'] + sp['w'], sp['y']), P(sp['x'] + sp['w'], sp['y'] + sp['h']), P(sp['x'], sp['y'] + sp['h'])], 'closed': True})
    no = str(sp.get('no', '')).split('-')[-1]
    add('A-FLOR-IDEN', 'text', {'at': P(sp['x'] + sp['w'] / 2, sp['y'] + sp['h'] / 2), 'text': no + ('♿' if '장애인' in str(sp.get('type', '')) else ''), 'height': 100 * K, 'justify': 'MC'})
for e in f['elevators']:
    x, y, w, h = e['x'], e['y'], e['w'], e['h']
    add('A-ELEV', 'pline', {'vertices': [P(x, y), P(x + w, y), P(x + w, y + h), P(x, y + h)], 'closed': True})
    add('A-ELEV', 'line', {'points': [P(x, y), P(x + w, y + h)]}); add('A-ELEV', 'line', {'points': [P(x + w, y), P(x, y + h)]})

# ---------------- 설비·가구
for fx in f.get('fixtures', []):
    if fx['kind'] not in FIXT_LAYER and not A.furniture: continue      # 가구는 옵션(기본 끔)
    x, y, w, h = fx['x'], fx['y'], fx['w'], fx['h']
    add(FIXT_LAYER.get(fx['kind'], 'B84-FURN'), 'pline', {'vertices': [P(x, y), P(x + w, y), P(x + w, y + h), P(x, y + h)], 'closed': True})

# ---------------- 실명 (박스 안)
for r in f['rooms']:
    if r.get('kind') == 'core' and r.get('corekind') in ('shaft', 'ev'): continue
    a = r['w'] * r['h']
    if a < 2.0: continue
    cx, cy = center(r)
    name = r['name'] if len(r['name']) <= 12 else r['name'][:10]
    th = T_WET if r['name'] in WET else T_ROOM
    if r['name'] in WET and a < 6: th = 200 * K
    wbox = tw(name, th) + 160 * K; hbox = th + 140 * K
    if wbox > r['w'] * M * 1.0 and r['w'] < r['h']:   # 좁은 방은 회전 안 하고 글자 축소
        th = max(110 * K, th * (r['w'] * M * 0.9) / wbox); wbox = tw(name, th) + 120 * K; hbox = th + 100 * K
    X, Y = cx * M, cy * M
    add('B84-TEXT', 'text', {'at': [X, Y], 'text': name, 'height': round(th, 1), 'justify': 'MC'})
    add('B84-TEXT', 'pline', {'vertices': [[X - wbox / 2, Y - hbox / 2], [X + wbox / 2, Y - hbox / 2], [X + wbox / 2, Y + hbox / 2], [X - wbox / 2, Y + hbox / 2]], 'closed': True})
    if a >= 8 and r.get('kind') == 'unitroom':
        add('B84-TEXT', 'text', {'at': [X, Y - hbox / 2 - 130 * K], 'text': '%.1f㎡' % a, 'height': 150 * K, 'justify': 'TC'})
for u in f.get('units', []):
    ids = [rooms[i] for i in u['rooms'] if i in rooms]
    if not ids: continue
    x0 = min(r['x'] for r in ids); y1 = max(r['y'] + r['h'] for r in ids)
    add('B84-TEXT', 'text', {'at': P(x0 + 0.2 * K, y1 - 0.2 * K), 'text': u['name'] + '호', 'height': 300 * K, 'justify': 'TL'})

# ---------------- 외곽선 + 치수(개구부 분할 / 전체)
ol = f['outline']
add('B84-OUTLINE', 'pline', {'vertices': [P(*p) for p in ol], 'closed': True})
cx0 = sum(p[0] for p in ol) / len(ol); cy0 = sum(p[1] for p in ol) / len(ol)
ext_walls = [w for w in f['walls'] if w['kind'] in ('exterior', 'basement')]
for i in range(len(ol)):
    a, b = ol[i], ol[(i + 1) % len(ol)]
    horiz = abs(a[1] - b[1]) < 1e-6; vert = abs(a[0] - b[0]) < 1e-6
    if not (horiz or vert) or math.hypot(b[0] - a[0], b[1] - a[1]) < 0.5: continue
    if horiz:
        c = a[1]; lo, hi = sorted((a[0], b[0])); sgn = -1 if c < cy0 else 1
    else:
        c = a[0]; lo, hi = sorted((a[1], b[1])); sgn = -1 if c < cx0 else 1
    # 분할점: 이 변 위의 개구부 가장자리와 이 변에 닿는 벽의 위치
    pts = {round(lo, 3), round(hi, 3)}
    for w in f['walls']:
        wa, wb = w['a'], w['b']
        for q in (wa, wb):
            on = abs((q[1] if horiz else q[0]) - c) < 0.2
            pos = q[0] if horiz else q[1]
            if on and lo - 1e-6 <= pos <= hi + 1e-6 and w['kind'] != 'exterior': pts.add(round(pos, 3))
        if w['kind'] == 'exterior' and abs(((wa[1] + wb[1]) / 2 if horiz else (wa[0] + wb[0]) / 2) - c) < 0.2 and (abs(wa[1] - wb[1]) < 1e-6 if horiz else abs(wa[0] - wb[0]) < 1e-6):
            L = math.hypot(wb[0] - wa[0], wb[1] - wa[1]); ux, uy = (wb[0] - wa[0]) / L, (wb[1] - wa[1]) / L
            for o in ops_by_wall.get(w['id'], []):
                if o['kind'] != 'window': continue
                for s in (max(0, o['at'] - o['w'] / 2), min(L, o['at'] + o['w'] / 2)):
                    pos = (wa[0] + ux * s) if horiz else (wa[1] + uy * s)
                    if lo <= pos <= hi: pts.add(round(pos, 3))
    pts = sorted(pts)
    # 너무 가까운 점 정리(0.3m 이하)
    clean = [pts[0]]
    for p in pts[1:]:
        if p - clean[-1] >= 0.3: clean.append(p)
    if clean[-1] != pts[-1]: clean[-1] = pts[-1]
    o1 = sgn * 1.4 * K; o2 = sgn * 2.8 * K
    if len(clean) > 2:
        for p, q in zip(clean, clean[1:]):
            if horiz: add('B84-DIMS', 'dimlinear', {'p1': P(p, c), 'p2': P(q, c), 'at': P((p + q) / 2, c + o1)})
            else: add('B84-DIMS', 'dimlinear', {'p1': P(c, p), 'p2': P(c, q), 'at': P(c + o1, (p + q) / 2)})
    if horiz: add('B84-DIMS', 'dimlinear', {'p1': P(lo, c), 'p2': P(hi, c), 'at': P((lo + hi) / 2, c + o2)})
    else: add('B84-DIMS', 'dimlinear', {'p1': P(c, lo), 'p2': P(c, hi), 'at': P(c + o2, (lo + hi) / 2)})

# ---------------- 도면 제목 (모델 공간, 평면 아래)
minx = min(p[0] for p in ol); miny = min(p[1] for p in ol); maxx = max(p[0] for p in ol); maxy = max(p[1] for p in ol)
ty = miny - 5.6 * K; mx = (minx + maxx) / 2
ttl = A.title or ('%s 평면도' % f['name'])
add('SHEET-TITLE', 'circle', {'center': P(mx - 8.5 * K, ty + 0.15 * K), 'radius': round(380 * K, 1)})
add('SHEET-TITLE', 'text', {'at': P(mx - 8.5 * K, ty + 0.15 * K), 'text': '1', 'height': 400 * K, 'justify': 'MC'})
add('SHEET-TITLE', 'text', {'at': P(mx - 7.6 * K, ty), 'text': ttl, 'height': T_TITLE, 'justify': 'ML'})
add('SHEET-TITLE', 'text', {'at': P(mx + 8.2 * K, ty), 'text': 'S=1/%d' % SC, 'height': 300 * K, 'justify': 'ML'})
add('SHEET-TITLE', 'line', {'points': [P(minx, ty - 0.55 * K), P(maxx, ty - 0.55 * K)]})
area = abs(sum(ol[i][0] * ol[(i + 1) % len(ol)][1] - ol[(i + 1) % len(ol)][0] * ol[i][1] for i in range(len(ol)))) / 2
add('B84-NOTE', 'text', {'at': P(minx, ty - 1.15 * K), 'text': '단위 mm | 문·창 표기: 폭x높이(cm÷10) · WD 여닫이 FSD 방화문 SD 미닫이 PW 창 PD 발코니문', 'height': 200 * K, 'justify': 'TL'})
add('B84-NOTE', 'text', {'at': P(minx, ty - 1.65 * K), 'text': 'FL %+.2fm · 층고 %.1fm · 바닥면적 %.1f㎡' % (f['elev'], f['height'], area), 'height': 200 * K, 'justify': 'TL'})

# ---------------- 실행
setup = [('style', {'name': 'A-TEXT', 'font': 'AppleGothic', 'current': True}), ('linetype', {'load': 'DASHDOT'}), ('linetype', {'load': 'DASHED'})]
for n, c, lw, lt in LAYERS:
    p = {'name': n, 'color': c, 'lineweight': lw}
    if lt: p['linetype'] = lt
    setup.append(('layer.new', p))
setup += [('ltscale', {'scale': SC}),
          ('dimstyle', {'name': 'B84-%d' % SC, 'DIMSCALE': SC, 'DIMTXT': 1.5, 'DIMASZ': 1.5, 'DIMEXE': 0.8, 'DIMEXO': 1.5, 'DIMGAP': 0.8, 'DIMTAD': 1, 'DIMDEC': 0,
                         'DIMCLRD': 4, 'DIMCLRE': 4, 'DIMCLRT': 4, 'current': True})]
units = list(wall_units) + list(atoms)   # 벽을 가장 먼저 그려야 해치 경계 검출이 다른 개체에 방해받지 않음
for lay, lst in by.items():
    units.append([('layer.current', {'name': lay})] + lst)
os.makedirs(os.path.dirname(OUT), exist_ok=True)


def run(cs, files):
    args = [CLI, 'run'] + (files if files else ['--metric'])
    for c, p in cs: args += ['--cmd', '%s %s' % (c, json.dumps(p, ensure_ascii=False))]
    args += ['--save', OUT] + (['--in-place'] if files else [])
    r = subprocess.run(args, capture_output=True, text=True)
    bad = [l for l in (r.stdout + r.stderr).splitlines() if 'error' in l.lower() or 'invalid' in l.lower()]
    return r.returncode, bad[:4]


print('setup', run(setup, []))
chunk = []; n = 0
for u in units:
    if len(chunk) + len(u) > 800 and chunk:
        rc, bad = run(chunk, [OUT]); n += len(chunk)
        if rc or bad: print('chunk', rc, bad)
        chunk = []
    chunk += u
if chunk: run(chunk, [OUT]); n += len(chunk)
print(FID, n, 'cmds ->', OUT)

# ---------------- 배치(레이아웃) + 뷰포트 + 표제란 + 창호 범례 / 확인 필요 목록 -> DXF 와 PDF
if not A.no_layout:
    SHEETS = {'A0': (1189, 841), 'A1': (841, 594), 'A2': (594, 420), 'A3': (420, 297)}
    ex = (maxx - minx + 2 * 3.5 * K) * 1000 / SC * 1000 / 1000      # 도면 폭(지면 mm) = 실제 mm / 축척
    ey = (maxy - miny + 9.0 * K) * 1000 / SC
    order = ['A3', 'A2', 'A1', 'A0']
    name = A.sheet
    while name in order:
        W, Hh = SHEETS[name]
        if ex <= W - 20 - 80 - 20 and ey <= Hh - 40: break
        if order.index(name) == len(order) - 1: break
        name = order[order.index(name) + 1]
    W, Hh = SHEETS[name]
    cx = (minx + maxx) / 2 * 1000; cy = (miny + maxy) / 2 * 1000 - 2.5 * K * 1000 / 2
    lay = 'A-%s-1-%d' % (FID, SC)
    tb = 80  # 표제란 폭(mm)
    ops = [('layout.new', {'name': lay, 'viewport': False}), ('layout.set', {'name': lay}),
           ('pagesetup', {'paper': name, 'landscape': True, 'margins': [5, 5, 5, 5]}),
           ('mview', {'option': 'fit', 'p1': [20, 20], 'p2': [W - 20 - tb, Hh - 20]}),
           ('viewport.set', {'handle': '{last}', 'scale': '1:%d' % SC, 'center': [round(cx, 1), round(cy, 1)]}),
           ('layer.current', {'name': 'SHEET-TITLE'}),
           ('pline', {'vertices': [[10, 10], [W - 10, 10], [W - 10, Hh - 10], [10, Hh - 10]], 'closed': True}),
           ('line', {'points': [[W - 10 - tb, 10], [W - 10 - tb, Hh - 10]]})]
    X0 = W - 10 - tb + 4; y = Hh - 24
    def T(txt, h=3.5, dy=8, bold=False):
        global y
        ops.append(('text', {'at': [X0, y], 'text': txt, 'height': h, 'justify': 'TL'})); y -= dy
    T(PROJECT or '프로젝트', 4.5, 10); T(ttl, 4, 9); T('축척 1/%d' % SC, 3.5); T('층: %s (FL %+.2fm)' % (f['name'], f['elev']), 3.5)
    T('용지 %s' % name, 3.0, 12)
    # 창호 범례: 규격별 개수
    cnt = {}
    for o in f['openings']:
        if '승강기' in o.get('type', ''): continue
        code = ('PD' if '바닥까지' in o['type'] else 'PW') if o['kind'] == 'window' else door_code(o)
        key = (code, '%gx%g' % (round(o['w'] * 10, 1), round(o['h'] * 10, 1)))
        cnt[key] = cnt.get(key, 0) + 1
    T('창호 범례', 3.5, 6)
    for (code, sz), c in sorted(cnt.items()):
        T('%-4s %-8s %d개' % (code, sz, c), 2.8, 4.5)
    y -= 6
    iss = [i for i in f.get('issues', []) if i.get('level') == 'warn'] if isinstance(f.get('issues'), list) else []
    T('확인 필요 (%d건)' % len(iss), 3.5, 6)
    for i in iss[:10]:
        T((i.get('msg') or '')[:34], 2.4, 4)
    rc, bad = run(ops, [OUT]); print('layout', lay, name, rc, bad)
    pdf = os.path.splitext(OUT)[0] + '.pdf'
    r = subprocess.run([CLI, 'run', OUT, '--cmd', 'plot ' + json.dumps({'path': pdf, 'layout': lay})], capture_output=True, text=True)
    print('pdf', pdf if os.path.exists(pdf) else r.stdout[-200:] + r.stderr[-200:])
