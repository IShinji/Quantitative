# -*- coding: utf-8 -*-
"""
数据源抽象层 (Data Source Abstraction)
======================================

本模块为「终极打板策略决策系统」提供可切换的数据后端：

- ``TushareDataSource``：原始 Tushare Pro 数据源（需 token，核心接口需 ≥5000 积分）。
- ``AKShareDataSource``：免费、无需 token 的 AKShare 数据源（数据来自东方财富/新浪）。

两个数据源对外暴露**与 Tushare ``pro`` 完全一致的方法名**，且返回的 ``pandas.DataFrame``
统一使用 **Tushare 兼容的列名与单位**。因此上层 ``app.py`` 只需把全局 ``pro`` 替换为
``make_datasource(...)`` 的返回对象，其余 1800 行业务逻辑（包括所有
``run_with_timeout(pro.xxx, ...)`` 调用）无需任何改动。

设计原则：
- 任何接口取数失败都返回**空 DataFrame**（而非抛异常），与上层「兜底默认值」逻辑配合，
  保证单一接口故障不会拖垮整条链路。
- 列名/单位换算全部封装在本模块内部，对调用方透明。

AKShare 模式下的保真度说明见 README。简言之：个股行情/涨停池/日线/资金流/龙虎榜席位
均可较好映射；「最强板块」由涨停池按行业聚合估算；「游资名录」由活跃营业部构建；
全市场行业映射默认惰性关闭（可用环境变量 ``AKSHARE_LOAD_INDUSTRY=1`` 开启）。
"""

import os
import time
import traceback
from datetime import datetime, timedelta

import pandas as pd


# --------------------------------------------------------------------------- #
# 公共工具
# --------------------------------------------------------------------------- #
def _empty(columns=None):
    """返回一个带指定列名的空 DataFrame。"""
    return pd.DataFrame(columns=columns or [])


def _retry(fn, *args, attempts=3, backoff=1.2, **kwargs):
    """
    对易抖动的网络接口做带退避的重试。
    东方财富/新浪公开接口在高频访问下偶发 RemoteDisconnected/空响应，
    单次失败不代表无数据，故重试若干次后再交由上层判定。
    """
    last = None
    for i in range(attempts):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            last = e
            if i < attempts - 1:
                time.sleep(backoff * (i + 1))
    raise last


def _symbol_of(ts_code):
    """'600519.SH' -> '600519'；'600519' -> '600519'。"""
    if not isinstance(ts_code, str):
        return None
    return ts_code.split('.')[0].strip()


def _ts_code_of(symbol):
    """
    '600519' -> '600519.SH'，按代码前缀推断交易所后缀。
    6/9 -> 上交所(.SH)；0/3 -> 深交所(.SZ)；4/8 -> 北交所(.BJ)。
    """
    symbol = str(symbol).strip().zfill(6)
    head = symbol[0]
    if head in ('6', '9'):
        suffix = 'SH'
    elif head in ('4', '8'):
        suffix = 'BJ'
    else:
        suffix = 'SZ'
    return f"{symbol}.{suffix}"


def _market_of(symbol):
    """为 akshare 资金流接口推断 market 参数（sh/sz/bj）。"""
    head = str(symbol).strip().zfill(6)[0]
    if head in ('6', '9'):
        return 'sh'
    if head in ('4', '8'):
        return 'bj'
    return 'sz'


def _norm_date_compact(value):
    """把各种日期表示规整为 'YYYYMMDD' 字符串。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value.replace('-', '').replace('/', '').strip()
    # datetime / date / pandas.Timestamp
    try:
        return value.strftime('%Y%m%d')
    except Exception:
        return str(value).replace('-', '').replace('/', '').strip()


def _norm_seal_time(value):
    """'092500' / 92500 -> '09:25:00'；非法输入返回 '15:00:00'。"""
    try:
        s = str(int(float(value))).zfill(6)
        return f"{s[0:2]}:{s[2:4]}:{s[4:6]}"
    except Exception:
        return '15:00:00'


# --------------------------------------------------------------------------- #
# 基类
# --------------------------------------------------------------------------- #
class BaseDataSource:
    """统一数据源接口。所有方法返回 Tushare 兼容列名的 DataFrame。"""

    name = 'base'

    def stock_basic(self, exchange='', list_status='L', fields=''):
        raise NotImplementedError

    def trade_cal(self, exchange='', is_open='1', end_date=None, **kwargs):
        raise NotImplementedError

    def daily(self, ts_code=None, start_date=None, end_date=None,
              trade_date=None, fields=None, **kwargs):
        raise NotImplementedError

    def daily_basic(self, trade_date=None, ts_code=None, **kwargs):
        raise NotImplementedError

    def limit_list_d(self, trade_date=None, limit_type='U', ts_code=None,
                     fields=None, **kwargs):
        raise NotImplementedError

    def limit_cpt_list(self, trade_date=None, **kwargs):
        raise NotImplementedError

    def top_list(self, trade_date=None, ts_code=None, **kwargs):
        raise NotImplementedError

    def moneyflow(self, trade_date=None, ts_code=None, **kwargs):
        raise NotImplementedError

    def hm_list(self, **kwargs):
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Tushare 数据源（薄封装，行为与改造前完全一致）
# --------------------------------------------------------------------------- #
class TushareDataSource(BaseDataSource):

    name = 'tushare'

    def __init__(self, token):
        import tushare as ts  # 惰性导入：未安装 tushare 时仍可使用 AKShare
        ts.set_token(token)
        self._pro = ts.pro_api()

    # 直接委托给底层 pro 对象，签名与 Tushare 一致
    def stock_basic(self, *args, **kwargs):
        return self._pro.stock_basic(*args, **kwargs)

    def trade_cal(self, *args, **kwargs):
        return self._pro.trade_cal(*args, **kwargs)

    def daily(self, *args, **kwargs):
        return self._pro.daily(*args, **kwargs)

    def daily_basic(self, *args, **kwargs):
        return self._pro.daily_basic(*args, **kwargs)

    def limit_list_d(self, *args, **kwargs):
        return self._pro.limit_list_d(*args, **kwargs)

    def limit_cpt_list(self, *args, **kwargs):
        return self._pro.limit_cpt_list(*args, **kwargs)

    def top_list(self, *args, **kwargs):
        return self._pro.top_list(*args, **kwargs)

    def moneyflow(self, *args, **kwargs):
        return self._pro.moneyflow(*args, **kwargs)

    def hm_list(self, *args, **kwargs):
        return self._pro.hm_list(*args, **kwargs)


# --------------------------------------------------------------------------- #
# AKShare 数据源（免费、无需 token）
# --------------------------------------------------------------------------- #
class AKShareDataSource(BaseDataSource):

    name = 'akshare'

    # limit_list_d 的标准列（与 app.py 的 LIMIT_D_FIELDS 对齐）
    _LIMIT_D_COLS = [
        'ts_code', 'trade_date', 'name', 'industry', 'close', 'pct_chg',
        'amount', 'float_mv', 'turnover_ratio', 'fd_amount', 'first_time',
        'open_times', 'limit_times',
    ]

    def __init__(self):
        import akshare as ak  # 在此导入，便于在未安装时给出清晰报错
        self._ak = ak
        self._zt_pool_cache = {}      # {trade_date: 涨停池 DataFrame}（原始中文列）
        self._industry_map = None     # {symbol: 行业}，惰性构建

    # ----- 涨停池缓存（limit_list_d 与 limit_cpt_list 共用，避免重复请求） ----- #
    def _get_zt_pool(self, trade_date):
        td = _norm_date_compact(trade_date)
        if td in self._zt_pool_cache:
            return self._zt_pool_cache[td]
        try:
            df = _retry(self._ak.stock_zt_pool_em, date=td)
        except Exception as e:
            print(f"[akshare] stock_zt_pool_em({td}) failed: {e}")
            df = _empty()
        self._zt_pool_cache[td] = df
        return df

    # ----- 全市场行业映射（默认惰性关闭，可 env 开启） ----- #
    def _get_industry_map(self):
        if self._industry_map is not None:
            return self._industry_map
        self._industry_map = {}
        if os.getenv('AKSHARE_LOAD_INDUSTRY', '0') != '1':
            return self._industry_map
        try:
            boards = self._ak.stock_board_industry_name_em()
            for _, b in boards.iterrows():
                bname = b.get('板块名称')
                if not bname:
                    continue
                try:
                    cons = self._ak.stock_board_industry_cons_em(symbol=bname)
                    for code in cons['代码'].astype(str):
                        self._industry_map[code.zfill(6)] = bname
                except Exception:
                    continue
            print(f"[akshare] industry map built: {len(self._industry_map)} stocks.")
        except Exception as e:
            print(f"[akshare] industry map build failed (degrade to empty): {e}")
        return self._industry_map

    # ------------------------------------------------------------------ #
    # stock_basic
    # ------------------------------------------------------------------ #
    def stock_basic(self, exchange='', list_status='L', fields=''):
        try:
            df = _retry(self._ak.stock_info_a_code_name)
        except Exception as e:
            print(f"[akshare] stock_info_a_code_name failed: {e}")
            return _empty(['ts_code', 'symbol', 'name', 'industry'])

        out = pd.DataFrame()
        out['symbol'] = df['code'].astype(str).str.zfill(6)
        out['name'] = df['name'].astype(str).str.replace(r'\s+', '', regex=True)
        out['ts_code'] = out['symbol'].map(_ts_code_of)

        ind_map = self._get_industry_map()
        out['industry'] = out['symbol'].map(lambda s: ind_map.get(s, '')) if ind_map else ''
        return out[['ts_code', 'symbol', 'name', 'industry']]

    # ------------------------------------------------------------------ #
    # trade_cal
    # ------------------------------------------------------------------ #
    def trade_cal(self, exchange='', is_open='1', end_date=None, **kwargs):
        try:
            df = _retry(self._ak.tool_trade_date_hist_sina)
        except Exception as e:
            print(f"[akshare] tool_trade_date_hist_sina failed: {e}")
            return _empty(['cal_date'])

        cal = df['trade_date'].map(_norm_date_compact)
        out = pd.DataFrame({'cal_date': cal})
        if end_date:
            out = out[out['cal_date'] <= _norm_date_compact(end_date)]
        out['is_open'] = 1  # 该接口仅返回交易日
        return out.reset_index(drop=True)

    # ------------------------------------------------------------------ #
    # daily（日线行情）
    # 主路径用东财 stock_zh_a_hist；失败/空时回退到新浪 stock_zh_a_daily
    # （不同数据主机，规避东财高频限流，并保证今日 EOD 数据可得）。
    # ------------------------------------------------------------------ #
    _DAILY_COLS = ['ts_code', 'trade_date', 'open', 'high', 'low',
                   'close', 'pre_close', 'pct_chg']

    def daily(self, ts_code=None, start_date=None, end_date=None,
              trade_date=None, fields=None, **kwargs):
        symbol = _symbol_of(ts_code)
        if not symbol:
            return _empty(self._DAILY_COLS)

        if trade_date and not (start_date or end_date):
            start_date = end_date = trade_date
        sd = _norm_date_compact(start_date) or '19900101'
        ed = _norm_date_compact(end_date) or datetime.now().strftime('%Y%m%d')

        # --- 主路径：东方财富 ---
        try:
            df = _retry(
                self._ak.stock_zh_a_hist,
                symbol=symbol, period='daily',
                start_date=sd, end_date=ed, adjust=''
            )
            if df is not None and not df.empty:
                out = pd.DataFrame()
                out['ts_code'] = ts_code
                out['trade_date'] = df['日期'].map(_norm_date_compact)
                out['open'] = pd.to_numeric(df['开盘'], errors='coerce')
                out['high'] = pd.to_numeric(df['最高'], errors='coerce')
                out['low'] = pd.to_numeric(df['最低'], errors='coerce')
                out['close'] = pd.to_numeric(df['收盘'], errors='coerce')
                out['pct_chg'] = pd.to_numeric(df['涨跌幅'], errors='coerce')
                # Tushare 提供 pre_close；东财无此列，用「收盘 − 涨跌额」反推。
                chg = pd.to_numeric(df['涨跌额'], errors='coerce')
                out['pre_close'] = out['close'] - chg
                return out.sort_values(by='trade_date', ascending=False).reset_index(drop=True)
        except Exception as e:
            print(f"[akshare] stock_zh_a_hist({symbol}) failed, fallback to sina: {e}")

        # --- 回退路径：新浪 ---
        return self._daily_sina(symbol, sd, ed, ts_code)

    def _daily_sina(self, symbol, sd, ed, ts_code):
        sina_symbol = f"{_market_of(symbol)}{symbol}"
        # 新浪无 pre_close/涨跌幅，需由前一交易日收盘推导；故把起始日向前多取 ~15 天，
        # 保证即便是「单日」请求也能拿到上一交易日来计算 pre_close，再裁回目标区间。
        try:
            pad_sd = (datetime.strptime(sd, '%Y%m%d') - timedelta(days=15)).strftime('%Y%m%d')
        except Exception:
            pad_sd = sd
        try:
            df = _retry(self._ak.stock_zh_a_daily,
                        symbol=sina_symbol, start_date=pad_sd, end_date=ed, adjust='')
        except Exception as e:
            print(f"[akshare] stock_zh_a_daily({sina_symbol}) failed: {e}")
            return _empty(self._DAILY_COLS)
        if df is None or df.empty:
            return _empty(self._DAILY_COLS)

        df = df.sort_values(by='date').reset_index(drop=True)
        out = pd.DataFrame()
        out['ts_code'] = ts_code
        out['trade_date'] = df['date'].map(_norm_date_compact)
        out['open'] = pd.to_numeric(df['open'], errors='coerce')
        out['high'] = pd.to_numeric(df['high'], errors='coerce')
        out['low'] = pd.to_numeric(df['low'], errors='coerce')
        out['close'] = pd.to_numeric(df['close'], errors='coerce')
        out['pre_close'] = out['close'].shift(1)
        out['pct_chg'] = (out['close'] / out['pre_close'] - 1.0) * 100.0
        # 裁回调用方请求的起始日（去掉为推导 pre_close 而多取的padding）
        out = out[out['trade_date'] >= sd]
        return out.sort_values(by='trade_date', ascending=False).reset_index(drop=True)

    # ------------------------------------------------------------------ #
    # daily_basic（每日指标：量比/换手/市值/振幅）
    # ------------------------------------------------------------------ #
    def daily_basic(self, trade_date=None, ts_code=None, **kwargs):
        symbol = _symbol_of(ts_code)
        cols = ['ts_code', 'trade_date', 'turnover_rate', 'turnover_ratio',
                'volume_ratio', 'circ_mv', 'amp']
        if not symbol:
            return _empty(cols)

        td = _norm_date_compact(trade_date)
        row = {'ts_code': ts_code, 'trade_date': td,
               'volume_ratio': None, 'circ_mv': None}

        # 换手率 / 振幅：从单日 K 线获取（避开被限流的全市场快照端点）
        try:
            hist = _retry(
                self._ak.stock_zh_a_hist,
                symbol=symbol, period='daily',
                start_date=td, end_date=td, adjust=''
            )
            if hist is not None and not hist.empty:
                r = hist.iloc[0]
                row['turnover_rate'] = float(pd.to_numeric(r.get('换手率'), errors='coerce'))
                row['turnover_ratio'] = row['turnover_rate']
                row['amp'] = float(pd.to_numeric(r.get('振幅'), errors='coerce'))
        except Exception as e:
            print(f"[akshare] daily_basic hist({symbol}) failed: {e}")

        # 流通市值：best-effort（个股信息端点在部分网络环境可能被限流）
        try:
            info = self._ak.stock_individual_info_em(symbol=symbol)
            kv = dict(zip(info['item'], info['value']))
            circ = pd.to_numeric(kv.get('流通市值'), errors='coerce')
            if pd.notna(circ):
                row['circ_mv'] = float(circ) / 10000.0  # 元 -> 万元（Tushare 约定）
        except Exception:
            pass

        return pd.DataFrame([row])

    # ------------------------------------------------------------------ #
    # limit_list_d（每日涨停个股）
    # ------------------------------------------------------------------ #
    def limit_list_d(self, trade_date=None, limit_type='U', ts_code=None,
                     fields=None, **kwargs):
        if limit_type and limit_type != 'U':
            # 仅涨停（'U'）在本系统中被使用；其余类型暂不支持，返回空。
            return _empty(self._LIMIT_D_COLS)

        pool = self._get_zt_pool(trade_date)
        if pool is None or pool.empty:
            return _empty(self._LIMIT_D_COLS)

        td = _norm_date_compact(trade_date)
        out = pd.DataFrame()
        out['ts_code'] = pool['代码'].astype(str).str.zfill(6).map(_ts_code_of)
        out['trade_date'] = td
        out['name'] = pool['名称'].astype(str)
        out['industry'] = pool['所属行业'].astype(str)
        out['close'] = pd.to_numeric(pool['最新价'], errors='coerce')
        out['pct_chg'] = pd.to_numeric(pool['涨跌幅'], errors='coerce')
        out['amount'] = pd.to_numeric(pool['成交额'], errors='coerce')          # 元
        out['float_mv'] = pd.to_numeric(pool['流通市值'], errors='coerce')      # 元
        out['turnover_ratio'] = pd.to_numeric(pool['换手率'], errors='coerce')  # %
        out['fd_amount'] = pd.to_numeric(pool['封板资金'], errors='coerce')     # 元
        out['first_time'] = pool['首次封板时间'].map(_norm_seal_time)
        out['open_times'] = pd.to_numeric(pool['炸板次数'], errors='coerce').fillna(0).astype(int)
        out['limit_times'] = pd.to_numeric(pool['连板数'], errors='coerce').fillna(1).astype(int)

        if ts_code:
            out = out[out['ts_code'] == ts_code]
        return out.reset_index(drop=True)

    # ------------------------------------------------------------------ #
    # limit_cpt_list（最强板块）—— 由涨停池按所属行业聚合估算
    # ------------------------------------------------------------------ #
    def limit_cpt_list(self, trade_date=None, **kwargs):
        pool = self._get_zt_pool(trade_date)
        cols = ['ts_code', 'name', 'trade_date', 'up_nums', 'rank']
        if pool is None or pool.empty or '所属行业' not in pool.columns:
            return _empty(cols)

        grp = (pool.groupby('所属行业').size()
               .reset_index(name='up_nums')
               .sort_values(by='up_nums', ascending=False)
               .reset_index(drop=True))
        out = pd.DataFrame()
        out['name'] = grp['所属行业'].astype(str)
        out['up_nums'] = grp['up_nums'].astype(int)
        out['rank'] = (grp.index + 1).astype(int)
        out['trade_date'] = _norm_date_compact(trade_date)
        out['ts_code'] = ''
        return out

    # ------------------------------------------------------------------ #
    # top_list（龙虎榜·席位明细）
    # ------------------------------------------------------------------ #
    def top_list(self, trade_date=None, ts_code=None, **kwargs):
        cols = ['ts_code', 'trade_date', 'name', 'buy_amt', 'sell_amt']
        symbol = _symbol_of(ts_code)
        if not symbol:
            return _empty(cols)
        td = _norm_date_compact(trade_date)

        frames = []
        for flag in ('买入', '卖出'):
            try:
                d = self._ak.stock_lhb_stock_detail_em(symbol=symbol, date=td, flag=flag)
                if d is not None and not d.empty:
                    frames.append(d)
            except Exception:
                # 该股当日未上龙虎榜时 akshare 可能抛异常 —— 视为无数据
                continue
        if not frames:
            return _empty(cols)

        detail = pd.concat(frames, ignore_index=True)
        out = pd.DataFrame()
        out['name'] = detail['交易营业部名称'].astype(str)              # 席位名 -> 与游资库匹配
        out['buy_amt'] = pd.to_numeric(detail.get('买入金额'), errors='coerce').fillna(0)   # 元
        out['sell_amt'] = pd.to_numeric(detail.get('卖出金额'), errors='coerce').fillna(0)  # 元
        out['ts_code'] = ts_code
        out['trade_date'] = td
        # 同一席位可能在买/卖两表各出现一次，按席位聚合
        out = (out.groupby(['ts_code', 'trade_date', 'name'], as_index=False)
               .agg({'buy_amt': 'sum', 'sell_amt': 'sum'}))
        return out

    # ------------------------------------------------------------------ #
    # moneyflow（资金流向）—— 用各级净额近似填充 Tushare 的买卖额字段
    # ------------------------------------------------------------------ #
    def moneyflow(self, trade_date=None, ts_code=None, **kwargs):
        cols = ['ts_code', 'trade_date',
                'buy_elg_amount', 'sell_elg_amount',
                'buy_lg_amount', 'sell_lg_amount',
                'buy_sm_amount', 'sell_sm_amount']
        symbol = _symbol_of(ts_code)
        if not symbol:
            return _empty(cols)
        td = _norm_date_compact(trade_date)

        try:
            df = _retry(self._ak.stock_individual_fund_flow,
                        stock=symbol, market=_market_of(symbol))
        except Exception as e:
            print(f"[akshare] stock_individual_fund_flow({symbol}) failed: {e}")
            return _empty(cols)
        if df is None or df.empty:
            return _empty(cols)

        df = df.copy()
        df['_d'] = df['日期'].map(_norm_date_compact)
        sel = df[df['_d'] == td]
        rec = (sel.iloc[-1] if not sel.empty else df.iloc[-1])  # 取目标日，否则最新

        def w(col):  # 元 -> 万元（Tushare moneyflow 单位为万元）
            return float(pd.to_numeric(rec.get(col), errors='coerce') or 0) / 10000.0

        # 把「净额」折叠到买入侧、卖出侧置 0，使下游
        # net_main = (buy_lg+buy_elg)-(sell_lg+sell_elg)、net_retail = buy_sm-sell_sm 结果正确。
        row = {
            'ts_code': ts_code,
            'trade_date': td,
            'buy_elg_amount': w('超大单净流入-净额'),
            'sell_elg_amount': 0.0,
            'buy_lg_amount': w('大单净流入-净额'),
            'sell_lg_amount': 0.0,
            'buy_sm_amount': w('小单净流入-净额'),
            'sell_sm_amount': 0.0,
        }
        return pd.DataFrame([row])

    # ------------------------------------------------------------------ #
    # hm_list（游资名录）—— 由近月活跃营业部构建
    # ------------------------------------------------------------------ #
    def hm_list(self, **kwargs):
        cols = ['name', 'desc', 'orgs']
        try:
            # 窗口取近 7 天：约千个活跃席位、耗时数秒，可稳定落在 15s 超时内。
            end = datetime.now().strftime('%Y%m%d')
            start = (datetime.now() - timedelta(days=7)).strftime('%Y%m%d')
            df = self._ak.stock_lhb_hyyyb_em(start_date=start, end_date=end)
        except Exception as e:
            print(f"[akshare] stock_lhb_hyyyb_em failed: {e}")
            return _empty(cols)
        if df is None or df.empty or '营业部名称' not in df.columns:
            return _empty(cols)

        names = df['营业部名称'].astype(str).dropna().unique().tolist()
        # name=营业部名（即下游 KB 的键），orgs=营业部名，desc 为占位风格标签。
        out = pd.DataFrame({
            'name': names,
            'desc': '活跃游资席位',
            'orgs': names,
        })
        return out


# --------------------------------------------------------------------------- #
# 工厂
# --------------------------------------------------------------------------- #
def make_datasource(name, token=None):
    """
    根据名称创建数据源。
    - name='tushare'：Tushare Pro（需有效 token）。
    - name='akshare'：AKShare（免费，无需 token）。
    任一后端初始化失败时打印诊断信息并抛出，便于启动期定位问题。
    """
    name = (name or 'tushare').strip().lower()
    print(f"--- Initializing data source: {name} ---")
    if name == 'akshare':
        return AKShareDataSource()
    if name == 'tushare':
        return TushareDataSource(token)
    raise ValueError(f"Unknown DATA_SOURCE='{name}'. Use 'tushare' or 'akshare'.")
