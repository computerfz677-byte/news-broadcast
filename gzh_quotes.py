# -*- coding: utf-8 -*-
"""
公众号个股跟踪 · 云端行情服务（news.chenghaha.club 分支 /gzh/）

职责：
  1. 解析同步上来的 web/gzh/index.html，取出每行的 (代码, 基准日) → 行情宇宙
  2. 用 tushare 自行拉取日线（按 trade_date 批量取全市场，一次调用覆盖全部代码）
  3. 计算「当前价 / 涨跌幅 / T+1..T+10」并落缓存
  4. 给 app.py 的 /api/gzh/quotes 提供快照

设计要点：
  - 本机只负责同步 HTML，行情数据完全由服务器自行拉取（用户约定）
  - 交易日历来自 tushare pro.trade_cal，基准日若非交易日自动回退到最近交易日
  - 缓存文件：<DATA_DIR>/gzh_quotes.json（按日增量，重复运行幂等）
"""
import io
import json
import os
import re
import threading
import time
from datetime import datetime, date, timedelta

APP_DIR = os.path.dirname(os.path.abspath(__file__))
GZH_DIR = os.environ.get('NEWS_GZH_DIR') or os.path.join(APP_DIR, 'web', 'gzh')
DATA_DIR = os.environ.get('NEWS_DATA_DIR') or APP_DIR
CACHE_PATH = os.environ.get('NEWS_GZH_CACHE') or os.path.join(DATA_DIR, 'gzh_quotes.json')
TOKEN_PATHS = [
    os.environ.get('TUSHARE_TOKEN_FILE', ''),
    '/home/ubuntu/radar-v1/.tushare_token',
    os.path.expanduser('~/.tushare_token'),
]
FWD_NS = [1, 2, 3, 4, 5, 10]
ROW_RE = re.compile(
    r'<tr class="srow[^"]*"[^>]*?data-code="([^"]*)"[^>]*?data-base="(\d{4}-\d{2}-\d{2})"')
CODE_RE = re.compile(r'^\d{6}$')

_lock = threading.Lock()
_state = {
    'closes': {},       # {trade_date: {code6: close}}
    'cal': [],          # 有序交易日列表 yyyy-mm-dd
    'updated': '',      # 上次刷新时间
    'refresh_ts': 0.0,
    'error': '',
    'universe_sig': '',   # universe 代码集合指纹：变更时重拉历史交易日
}


def log(msg):
    line = '[gzh] %s' % msg
    try:
        with io.open(os.path.join(DATA_DIR, '看板运行日志.txt'), 'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), line))
    except Exception:
        pass
    print(line)


# ------------------------------------------------------------------ 工具
def read_token():
    env = (os.environ.get('TUSHARE_TOKEN') or '').strip()
    if env:
        return env
    for p in TOKEN_PATHS:
        if p and os.path.isfile(p):
            try:
                with io.open(p, 'r', encoding='utf-8') as f:
                    t = f.read().strip()
                if t:
                    return t
            except Exception:
                continue
    return ''


_pro = None


def get_pro():
    global _pro
    if _pro is not None:
        return _pro
    import tushare as ts
    tok = read_token()
    if not tok:
        raise RuntimeError('no tushare token')
    ts.set_token(tok)
    _pro = ts.pro_api()
    return _pro


def to_ts_code(code6):
    if code6.startswith('6'):
        return code6 + '.SH'
    if code6.startswith(('0', '3')):
        return code6 + '.SZ'
    if code6.startswith(('8', '4')):
        return code6 + '.BJ'
    return code6 + '.SH'


def parse_universe():
    """从云端 index.html 解析 (代码, 基准日) 列表"""
    path = os.path.join(GZH_DIR, 'index.html')
    out = []
    try:
        with io.open(path, 'r', encoding='utf-8', errors='replace') as f:
            html = f.read()
    except Exception as e:
        log('read index fail: %s' % e)
        return out
    for code, base in ROW_RE.findall(html):
        code = code.strip()
        if not CODE_RE.match(code):
            continue
        out.append((code, base))
    return out


# ------------------------------------------------------------------ 缓存
def load_cache():
    try:
        with io.open(CACHE_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and 'closes' in d:
            _state['closes'] = d.get('closes') or {}
            _state['cal'] = d.get('cal') or []
            _state['updated'] = d.get('updated') or ''
            _state['universe_sig'] = d.get('universe_sig') or ''
            return True
    except Exception:
        pass
    return False


def save_cache():
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with io.open(CACHE_PATH, 'w', encoding='utf-8') as f:
            json.dump({'closes': _state['closes'], 'cal': _state['cal'],
                       'updated': _state['updated'],
                       'universe_sig': _state.get('universe_sig', '')},
                      f, ensure_ascii=False)
    except Exception as e:
        log('save cache fail: %s' % e)


# ------------------------------------------------------------------ 交易日历
def fetch_cal(pro):
    start = (date.today() - timedelta(days=400)).strftime('%Y%m%d')
    end = (date.today() + timedelta(days=60)).strftime('%Y%m%d')
    df = pro.trade_cal(exchange='SSE', start_date=start, end_date=end, fields='cal_date,is_open')
    days = []
    for d in df[df['is_open'] == 1]['cal_date'].tolist():
        days.append('%s-%s-%s' % (d[:4], d[4:6], d[6:8]))
    days.sort()
    return days


# ------------------------------------------------------------------ 刷新
def refresh(force=False):
    """拉取日线并计算指标。返回 True 表示有更新。"""
    with _lock:
        if not force and time.time() - _state['refresh_ts'] < 300:
            return False
        _state['refresh_ts'] = time.time()
    try:
        rows = parse_universe()
        if not rows:
            log('no rows parsed from index.html')
            return False
        codes = sorted(set(c for c, _ in rows))
        code_set = set(codes)
        base_dates = sorted(set(b for _, b in rows))

        pro = get_pro()
        cal = fetch_cal(pro)
        if cal:
            _state['cal'] = cal
        cal = _state['cal']

        # 需要拉取的交易日：各基准日 + 其后 10 个交易日，以及最近两个交易日
        need = set()
        for b in base_dates:
            bd = b
            # 基准日若非交易日 → 回退到 <= b 的最近交易日
            prev = [d for d in cal if d <= b]
            if not prev:
                continue
            bd = prev[-1]
            need.add(bd)
            idx = cal.index(bd)
            for n in range(1, 11):
                j = idx + n
                if j < len(cal):
                    need.add(cal[j])
        if cal:
            need.add(cal[-1])
            if len(cal) > 1:
                need.add(cal[-2])

        # universe 指纹：index.html 新增文章/个股后代码集合变化，
        # 旧缓存里这些新代码在历史交易日缺失，必须整批重拉
        import hashlib
        sig = hashlib.md5((','.join(codes)).encode('utf-8')).hexdigest()
        universe_changed = sig != _state.get('universe_sig', '')

        closes = _state['closes']
        if universe_changed:
            todo = sorted(need)
            log('universe changed (%d codes) -> full refetch of %d trade dates'
                % (len(code_set), len(todo)))
        else:
            todo = sorted(d for d in need if d not in closes)
        if todo:
            log('fetch daily for %d trade dates (%d cached)' % (len(todo), len(closes)))
        for d in todo:
            try:
                df = pro.daily(trade_date=d.replace('-', ''))
                m = {}
                for ts_code, close in zip(df['ts_code'].tolist(), df['close'].tolist()):
                    c = ts_code.split('.')[0]
                    if c in code_set:
                        try:
                            m[c] = float(close)
                        except Exception:
                            pass
                closes[d] = m
            except Exception as e:
                log('daily %s fail: %s' % (d, e))
            time.sleep(0.12)
        _state['closes'] = closes
        _state['universe_sig'] = sig
        _state['updated'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        save_cache()
        log('refresh done: %d codes, %d trade dates, updated=%s'
            % (len(code_set), len(closes), _state['updated']))
        return True
    except Exception as e:
        _state['error'] = '%s: %s' % (type(e).__name__, str(e)[:200])
        log('refresh error: %s' % _state['error'])
        return False


# ------------------------------------------------------------------ 快照
def _series(code):
    """返回该代码按时间排序的 [(date, close)]"""
    out = []
    for d in sorted(_state['closes'].keys()):
        v = _state['closes'][d].get(code)
        if v:
            out.append((d, v))
    return out


def snapshot():
    """构造前端需要的快照：{ 'code|base': {price, pct, t:{n:pct}} }"""
    rows = parse_universe()
    closes = _state['closes']
    cal = _state['cal']
    out = {}
    for code, base in rows:
        key = '%s|%s' % (code, base)
        if key in out:
            continue
        ser = [(d, closes[d][code]) for d in sorted(closes.keys()) if code in closes[d]]
        if not ser:
            continue
        price = ser[-1][1]
        pct = None
        if len(ser) >= 2:
            pct = (price / ser[-2][1] - 1.0) * 100.0
        # 基准日收盘（基准日非交易日 → <= base 的最近交易日）
        base_close = None
        prev = [d for d, _ in ser if d <= base]
        if prev:
            base_close = dict(ser)[prev[-1]]
        t = {}
        if base_close:
            bser = [d for d, _ in ser]
            if base in bser:
                idx = bser.index(base)
            else:
                idx = max(i for i, d in enumerate(bser) if d <= base)
            for n in FWD_NS:
                j = idx + n
                if j < len(bser):
                    t[str(n)] = (ser[j][1] / base_close - 1.0) * 100.0
        out[key] = {
            'price': round(price, 4),
            'pct': round(pct, 4) if pct is not None else None,
            'base_close': round(base_close, 4) if base_close else None,
            't': {k: round(v, 4) for k, v in t.items()},
            'trade_day': ser[-1][0],
        }
    return {
        'updated': _state['updated'],
        'error': _state['error'],
        'codes': len(out),
        'rows': out,
    }


def ensure_loaded():
    if not _state['closes']:
        load_cache()


def universe_changed():
    """index.html 中的代码集合是否已变化（新增文章/个股）"""
    rows = parse_universe()
    if not rows:
        return False
    codes = sorted(set(c for c, _ in rows))
    import hashlib
    sig = hashlib.md5((','.join(codes)).encode('utf-8')).hexdigest()
    return sig != _state.get('universe_sig', '')


def refresh_worker():
    """后台线程：服务启动后拉一次，之后每天收盘后拉一次"""
    while True:
        try:
            ensure_loaded()
            now = datetime.now()
            hhmm = now.strftime('%H:%M')
            due = (hhmm >= '09:10' and hhmm < '09:40') or (hhmm >= '16:10' and hhmm < '16:45')
            if due:
                refresh(force=True)
            elif not _state['closes']:
                refresh(force=True)
            elif universe_changed():
                # index.html 新增文章 → 代码集合变化，旧缓存缺新代码，需立即整批重拉
                log('universe changed -> trigger refresh')
                refresh(force=True)
        except Exception as e:
            log('worker error: %s' % e)
        time.sleep(300)


if __name__ == '__main__':
    load_cache()
    refresh(force=True)
    s = snapshot()
    print('codes=%s updated=%s' % (s['codes'], s['updated']))
    for k in list(s['rows'])[:5]:
        print(k, s['rows'][k])
