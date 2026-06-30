import os
import json
from flask import Flask, jsonify, request, render_template, send_file
from flask_cors import CORS
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from apscheduler.schedulers.background import BackgroundScheduler
import traceback
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import math
import io
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib import colors

# --- 初始化与配置 ---
app = Flask(__name__, template_folder='../', static_folder='../static')
CORS(app)

# --- 数据源选择（可切换 Tushare / AKShare）---
# DATA_SOURCE=tushare（默认，需 token + ≥5000 积分） 或 akshare（免费，无需 token）。
# 通过环境变量配置，避免把 token 写进代码：
#   DATA_SOURCE=akshare python app.py
#   DATA_SOURCE=tushare TUSHARE_TOKEN=xxxx python app.py
from datasource import make_datasource
DATA_SOURCE = os.getenv('DATA_SOURCE', 'tushare')
TUSHARE_TOKEN = os.getenv('TUSHARE_TOKEN', '自己的token')
pro = make_datasource(DATA_SOURCE, TUSHARE_TOKEN)
CACHE_FILE = 'cache.json'
CACHE_DIR = 'backend/daily_cache'
FONTS_DIR = 'fonts'

# --- 任务状态管理 ---
JOB_STATE = {
    'is_running': False,
    'progress': 0,
    'total': 0,
    'message': '任务尚未开始'
}
executor = ThreadPoolExecutor(max_workers=1)

# --- PDF字体注册 ---
try:
    font_path = os.path.join(FONTS_DIR, 'simsun.ttf') # 改为使用宋体
    if os.path.exists(font_path):
        pdfmetrics.registerFont(TTFont('Songti', font_path)) # 注册为Songti
        print("Successfully registered font 'Songti'.")
    else:
        print("Warning: 'simsun.ttf' not found in 'fonts' directory. PDF reports may not display Chinese characters correctly.")
except Exception as e:
    print(f"Error registering font: {e}")


# --- 新接口 limit_list_d 的字段列表 ---
LIMIT_D_FIELDS = [
    'ts_code', 'trade_date', 'name', 'industry', 'close', 'pct_chg', 'amount', 
    'float_mv', 'turnover_ratio', 'fd_amount', 'first_time', 'open_times', 'limit_times'
]

def run_with_timeout(func, *args, timeout=15, **kwargs):
    """
    带超时的函数执行器，防止任何API调用卡死整个应用。
    返回一个元组 (result, error_message)
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(func, *args, **kwargs)
        try:
            return future.result(timeout=timeout), None
        except TimeoutError:
            msg = f"Function timed out after {timeout} seconds."
            print(msg)
            return None, msg
        except Exception as e:
            func_name = "unknown_function"
            if hasattr(func, '__name__'):
                func_name = func.__name__
            elif hasattr(func, 'func') and hasattr(func.func, '__name__'): # For functools.partial
                func_name = func.func.__name__
            msg = f"Function {func_name} raised an exception: {e}"
            print(msg)
            return None, msg

# --- 新增：游资知识库 ---
GLOBAL_FAMOUS_TRADERS_KB = {}

def load_famous_traders_kb():
    """从Tushare加载最新的游资名录并构建知识库"""
    global GLOBAL_FAMOUS_TRADERS_KB
    print("Loading famous traders knowledge base from Tushare API...")
    try:
        # 调用新的 hm_list 接口
        df, err = run_with_timeout(pro.hm_list)
        if err or df is None or df.empty:
            print(f"Warning: Failed to fetch famous traders list from Tushare or list is empty. Error: {err}")
            return

        # 转换数据结构: 假设 'orgs' 列是逗号分隔的券商营业部名称字符串
        traders_kb = {}
        for _, row in df.iterrows():
            trader_name = row.get('name', '未知游资')
            trader_desc = row.get('desc', '风格未知')
            orgs_str = row.get('orgs')

            if orgs_str and isinstance(orgs_str, str):
                org_list = [org.strip() for org in orgs_str.split(',')]
                for org in org_list:
                    if org: # 确保分割后不为空
                        traders_kb[org] = (trader_name, trader_desc)
        
        GLOBAL_FAMOUS_TRADERS_KB = traders_kb
        print(f"Successfully loaded {len(df)} traders, mapped to {len(GLOBAL_FAMOUS_TRADERS_KB)} brokerage seats.")

    except Exception as e:
        print(f"!!! CRITICAL ERROR loading famous traders KB: {e}")
        traceback.print_exc()

# --- 系统初始化：创建缓存目录 ---
if not os.path.exists(CACHE_DIR):
    os.makedirs(CACHE_DIR)
    print(f"Created cache directory: {CACHE_DIR}")
if not os.path.exists(FONTS_DIR):
    os.makedirs(FONTS_DIR)
    print(f"Created fonts directory: {FONTS_DIR}")

load_famous_traders_kb()

try:
    ALL_STOCKS_DF = pro.stock_basic(exchange='', list_status='L', fields='ts_code,symbol,name,industry')
    print(f"Loaded {len(ALL_STOCKS_DF)} stocks for code mapping.")
except Exception as e:
    print(f"Error loading stock list: {e}")
    ALL_STOCKS_DF = pd.DataFrame()

# --- 辅助函数 ---
def get_ts_code(code_input):
    if not isinstance(code_input, str) or not code_input: return None
    code_input = code_input.strip().upper()
    if '.' in code_input: return code_input
    if code_input.isdigit() and not ALL_STOCKS_DF.empty:
        stock_info = ALL_STOCKS_DF[ALL_STOCKS_DF['symbol'] == code_input]
        return stock_info.iloc[0]['ts_code'] if not stock_info.empty else None
    # 增加按名称直接查找
    if not ALL_STOCKS_DF.empty:
        stock_info = ALL_STOCKS_DF[ALL_STOCKS_DF['name'] == code_input]
        return stock_info.iloc[0]['ts_code'] if not stock_info.empty else None
    return None

# --- 核心路由 ---
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/search_stocks', methods=['GET'])
def search_stocks():
    query = request.args.get('q', '').strip().lower()
    if not query or len(query) < 2:
        return jsonify([])

    try:
        # 同时在代码和名称中搜索，提高匹配率
        symbol_matches = ALL_STOCKS_DF[ALL_STOCKS_DF['symbol'].str.lower().str.contains(query, na=False)]
        name_matches = ALL_STOCKS_DF[ALL_STOCKS_DF['name'].str.lower().str.contains(query, na=False)]
        
        # 合并结果并去重
        combined = pd.concat([symbol_matches, name_matches]).drop_duplicates(subset=['ts_code'])
        
        # 格式化并返回前10条结果
        results = combined.head(10)[['name', 'ts_code']].to_dict('records')
        return jsonify(results)
    except Exception as e:
        print(f"Error in search_stocks: {e}")
        return jsonify([])

# --- 终极融合模型 ---

# V4概率模型 (已修复接口依赖)
def calculate_probability_v4(stock_details):
    try:
        W = {'f1': 0.5, 'f2': 0.3, 'f3': 0.2} 
        scores = {}
        limit_times = stock_details.get('limit_times', 1)
        scores['f1_score'] = min(limit_times / 5, 1) * 100
        fd_amount = stock_details.get('fd_amount', 0) / 10000
        circ_mv = stock_details.get('circ_mv', 1) / 10000
        scores['f2_score'] = min((fd_amount / circ_mv) / 0.03, 1) * 100 if circ_mv > 0 else 0
        amp = stock_details.get('amp', 0)
        open_times_score = 100
        amp_score = max(0, 100 - amp * 5)
        scores['f3_score'] = open_times_score * 0.3 + amp_score * 0.7
        raw_score = scores['f1_score']*W['f1'] + scores['f2_score']*W['f2'] + scores['f3_score']*W['f3']
        probability = 1 / (1 + np.exp(-(raw_score - 65) / 10))
        return probability * 100, scores
    except Exception:
        traceback.print_exc()
        return 0, {}

# V5 新一代概率模型: 核心是预测次日继续涨停的潜力
def calculate_probability_v5(stock_details, plate_strength_map=None):
    """
    基于同花顺数据，从多个维度计算次日继续涨停的概率。
    V5.1: 融入最强板块分析
    """
    try:
        if plate_strength_map is None:
            plate_strength_map = {}

        # --- 权重配置 ---
        W = {'seal': 30, 'turnover': 20, 'stability': 20, 'plate': 30}

        # --- 维度1: 封单强度 (30分) ---
        # 新接口 fd_amount(万元) 和 float_mv(万元) 单位一致，可以直接计算比率
        limit_amount = stock_details.get('fd_amount', 0) 
        free_float = stock_details.get('float_mv', 1)
        seal_ratio = (limit_amount / free_float) * 100 if free_float > 0 else 0
        f1_score = min(seal_ratio / 3, 1) * W['seal']
        # 'status'字段已废弃，移除'一字板'加分项

        # --- 维度2: 市场人气 (20分) ---
        turnover_rate = stock_details.get('turnover_ratio', 5) # 使用新字段 turnover_ratio
        if 3 <= turnover_rate <= 15:
            f2_score = W['turnover']
        elif turnover_rate < 3:
            f2_score = W['turnover'] / 2 + (turnover_rate / 3) * (W['turnover'] / 2)
        else:
            f2_score = max(0, W['turnover'] - (turnover_rate - 15) * 2)
        
        # --- 维度3: 封板稳定性 (20分) ---
        amp = stock_details.get('amp', 15)
        amp_score = max(0, (W['stability'] / 2) * (1 - amp / 20))
        open_times = stock_details.get('open_times', 0)
        open_score = max(0, (W['stability'] / 2) - open_times * 5)
        f3_score = amp_score + open_score
        
        # --- 维度4: 板块强度 (30分) ---
        f4_score = W['plate'] / 6 # 默认给5分
        # 使用 industry 字段代替已废弃的 lu_desc
        concept_str = stock_details.get('industry', '') 
        if concept_str:
            main_concept = concept_str.split('+')[0]
            if main_concept in plate_strength_map:
                plate_info = plate_strength_map[main_concept]
                rank = plate_info.get('rank', 20)
                up_nums = plate_info.get('up_nums', 0)
                
                rank_score = max(0, (W['plate'] / 2) - (rank - 1) * 1.5)
                up_nums_score = min(up_nums / 10.0, 1) * (W['plate'] / 2)
                f4_score = rank_score + up_nums_score

        # --- 综合评分与概率转换 ---
        raw_score = f1_score + f2_score + f3_score + f4_score
        
        # 'limit_up_suc_rate'字段已废弃，直接使用原始分
        final_score = raw_score
        
        probability = 1 / (1 + np.exp(-(final_score - 65) / 8))
        
        # --- 为前端显示重构三因子评分 ---
        f1_display = ((f4_score / W['plate']) * 60) + ((f2_score / W['turnover']) * 40)
        f2_display = (f1_score / W['seal']) * 100
        f3_display = (f3_score / W['stability']) * 100
        scores = {'f1_score': f1_display, 'f2_score': f2_display, 'f3_score': f3_display}

        return probability * 100, scores
    except Exception:
        traceback.print_exc()
        return 0, {}

# V6 新一代六维评估及概率模型
def calculate_probability_v6(stock_info, daily_df, lhb_df, moneyflow_df, plate_strength_map):
    """
    基于六维核心因子，通过动态权重和非线性评分，计算次日连板概率。
    - **题材驱动**: 板块强度和地位
    - **资金结构**: 龙虎榜数据分析
    - **封单强度**: 封单金额、时间、开板次数
    - **形态溢价**: K线及历史位置分析
    - **市场人气**: 换手率和量比
    - **上涨动能**: 连板高度
    返回: (最终概率, {各维度评分详情})
    """
    scores = {}

    # --- 1. 上涨动能 (Momentum) ---
    limit_times = stock_info.get('limit_times', 1)
    # 分数与连板次数正相关，但效果边际递减
    scores['上涨动能'] = min(100, 25 * math.log(limit_times + 1) * (limit_times) + 20) if limit_times > 1 else 15
    
    # --- 2. 封单强度 (Sealing Power) ---
    core_strength_rating, core_strength_score, _ = analyze_core_sealing_strength(stock_info)
    scores['封单强度'] = core_strength_score

    # --- 3. 市场人气 (Popularity) ---
    turnover_rate = stock_info.get('turnover_ratio', 5)
    vol_ratio = stock_info.get('volume_ratio', 1)

    # --- FIX: Handle NoneType/NaN from API data ---
    if turnover_rate is None or (isinstance(turnover_rate, float) and math.isnan(turnover_rate)):
        turnover_rate = 5 # Fallback to a neutral value
    if vol_ratio is None or (isinstance(vol_ratio, float) and math.isnan(vol_ratio)):
        vol_ratio = 1 # Fallback to a neutral value
    
    # 换手率理想区间[5, 20]，量比 > 1.5
    turnover_score = 0
    if 5 <= turnover_rate <= 20: turnover_score = 100
    elif turnover_rate < 5: turnover_score = turnover_rate / 5 * 80
    else: turnover_score = max(0, 100 - (turnover_rate - 20) * 10)
    vol_score = min(vol_ratio / 2.5, 1) * 100
    scores['市场人气'] = turnover_score * 0.7 + vol_score * 0.3

    # --- 4. 形态溢价 (Pattern Premium) ---
    morph_rating, morph_premium, morph_desc = analyze_morphology_daily_v3(stock_info, daily_df)
    pattern_score_map = {
        "历史溢价极高": 100, "历史溢价非常高": 95, "历史溢价很高": 90,
        "历史溢价较高": 80, "历史溢价中等": 60, "历史溢价较低": 30
    }
    scores['形态溢价'] = pattern_score_map.get(morph_premium, 50)

    # --- 5. 资金结构 (Capital Structure) ---
    capital_game, _ = analyze_capital_game(lhb_df, moneyflow_df)
    capital_score = 50 # 默认市场合力
    if "游资" in capital_game or "星光熠熠" in capital_game: capital_score = 95
    elif "机构" in capital_game: capital_score = 85
    elif lhb_df is None or lhb_df.empty: capital_score = 40 # 无榜单关注度低
    scores['资金结构'] = capital_score

    # --- 6. 题材驱动 (Theme Driver) ---
    theme_status, theme_desc = analyze_theme_lifecycle(stock_info)
    theme_score = 40 # 默认
    if "龙头" in theme_desc: theme_score += 30
    if "高潮期" in theme_status: theme_score += 50
    elif "发酵期" in theme_status: theme_score += 30
    elif "萌芽期" in theme_status: theme_score += 15
    scores['题材驱动'] = min(100, theme_score)

    # --- 动态权重分配 ---
    if limit_times == 1: # 首板更看重逻辑（题材、形态、资金）
        W = {'上涨动能': 0.05, '封单强度': 0.20, '市场人气': 0.15, '形态溢价': 0.25, '资金结构': 0.15, '题材驱动': 0.20}
    else: # 连板更看重趋势（动能、封单、人气）
        W = {'上涨动能': 0.25, '封单强度': 0.25, '市场人气': 0.20, '形态溢价': 0.05, '资金结构': 0.10, '题材驱动': 0.15}

    # --- 计算加权总分和最终概率 ---
    raw_score = sum(scores[key] * W[key] for key in scores)
    
    # 使用Sigmoid函数将得分映射到概率，调整拐点和陡峭度以提高区分度
    probability = 1 / (1 + math.exp(-(raw_score - 55) / 8))
    
    return probability * 100, scores

# 恢复的 V3 超级操盘预案生成器
def generate_super_op_plan(stock_info, probability, scores, backtest_stats, capital=100000):
    win_rate = backtest_stats.get('win_rate', 0)
    win_rate_display = f"{win_rate:.1f}%" if isinstance(win_rate, (int, float)) else str(win_rate)

    avg_premium = backtest_stats.get('avg_premium', 0)
    avg_premium_display = f"<strong>{avg_premium:.2f}%</strong>" if isinstance(avg_premium, (int, float)) else f"<strong>{avg_premium}</strong>"

    plan = f"""
    <div class='report-section'>
        <h3>第一章：核心诊断报告</h3>
        <div class='metric-grid'>
            <div class='metric-card'>
                <span class='metric-label'>综合潜力评估</span>
                <span class='metric-value highlight'>{probability:.1f}分</span>
            </div>
            <div class='metric-card'>
                <span class='metric-label'>模型可信度</span>
                <span class='metric-value'>{win_rate_display}</span>
            </div>
        </div>
        <h4>核心因子剖析 (Why):</h4>
        <ul class='factor-list'>
            <li><span class='factor-name'>F1-市场动能</span>: <span class='factor-score'>{scores.get('f1_score', 0):.1f}/100</span>. 当前为 <strong>{stock_info.get('limit_times',1)}连板</strong>，市场辨识度高。</li>
            <li><span class='factor-name'>F2-资金强度</span>: <span class='factor-score'>{scores.get('f2_score', 0):.1f}/100</span>. 封单额与流通市值比值健康，资金锁仓意愿明确。</li>
            <li><span class='factor-name'>F3-封板稳定性</span>: <span class='factor-score'>{scores.get('f3_score', 0):.1f}/100</span>. 振幅合理，显示多头控盘较为稳固。</li>
        </ul>
    </div>
    """
    pos_ratio = 0
    if probability > 85: pos_ratio = 0.3
    elif probability > 70: pos_ratio = 0.15

    plan += f"""
    <div class='report-section'>
        <h3>第二章：情景化操盘预案</h3>
        <h4>1. 资金与仓位 (How):</h4>
    """
    if pos_ratio > 0:
        plan += f"""
        <div class='plan-grid'>
            <div class='plan-card plan-positive'>
                <span class='plan-label'>策略等级</span><span class='plan-value'>积极出击</span>
            </div>
            <div class='plan-card plan-positive'>
                <span class='plan-label'>建议仓位</span><span class='plan-value'>{pos_ratio*100:.0f}%</span>
            </div>
        </div>
        """
    else:
        plan += f"""
        <div class='plan-grid'>
            <div class='plan-card plan-neutral'>
                <span class='plan-label'>策略等级</span><span class='plan-value'>谨慎观察</span>
            </div>
            <div class='plan-card plan-neutral'>
                <span class='plan-label'>建议仓位</span><span class='plan-value'>0%</span>
            </div>
        </div>
        <p class='plan-note'>综合评分未达出击标准，风险大于机会。</p>
        """

    if pos_ratio > 0:
        mode = "连板接力" if stock_info.get('limit_times', 1) > 1 else "首板挖掘"
        plan += f"""
        <h4>2. 买入点研判 ({mode}):</h4>
        <p class='plan-note'>{'若次日大幅高开(>5%)，观察换手后能否继续封板，可在回封瞬间介入；若平开或小幅高开，关注承接力度，可在放量突破分时均线时跟随。' if mode == '连板接力' else '次日若高开，回踩不破分时均线是介入点；若竞价不及预期，需等待盘中出现明确的攻击波形再做决策。'}</p>
        
        <h4>3. 卖出(止盈)策略:</h4>
        <p class='plan-note'>基于 {avg_premium_display} 的历史平均溢价进行决策。若快速冲高超过均值可分批止盈，若不及预期应果断清仓。</p>

        <h4>4. 风险控制(止损)策略:</h4>
        <p class='plan-note'><strong>硬性止损: -7%</strong>。此外，若高开低走，盘中跌破开盘价且无法收回，是危险信号，应择机离场。</p>
        """
    plan += "</div>"
    return plan

def generate_hexagon_svg(scores_dict):
    """
    根据6个维度的评分（0-100），生成一个六边形雷达图的SVG字符串。
    V2.1: 再次调整尺寸和字体，确保标签完全可见。
    """
    size = 360 # 增大画布，提供更多边缘空间
    center_x, center_y = size / 2, size / 2
    radius = size * 0.32 # 相对减小半径，防止图形主体过大
    labels = list(scores_dict.keys())
    scores = list(scores_dict.values())
    
    svg_parts = []
    
    # --- SVG and Styles Defs ---
    svg_parts.append(f'<svg viewBox="0 0 {size} {size}" xmlns="http://www.w3.org/2000/svg" style="max-width: 100%; height: auto;">')
    svg_parts.append("""
    <style>
        .grid-line { stroke: #e0e0e0; stroke-width: 0.5; }
        .data-polygon-fill { fill: rgba(0, 123, 255, 0.2); }
        .data-polygon-stroke { stroke: rgba(0, 123, 255, 0.8); stroke-width: 1.5; }
        .label-text { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; font-size: 13px; fill: #333; font-weight: 500; }
        .score-text { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; font-size: 11px; fill: #666; }
    </style>
    """)

    # --- Calculate points ---
    angle_offset = -math.pi / 2 # Start from top
    points_data = []
    for i in range(6):
        angle = angle_offset + (2 * math.pi / 6) * i
        points_data.append({
            "label": labels[i],
            "score": scores[i],
            "angle": angle,
            "x": center_x + radius * math.cos(angle),
            "y": center_y + radius * math.sin(angle),
            "data_x": center_x + radius * (scores[i] / 100.0) * math.cos(angle),
            "data_y": center_y + radius * (scores[i] / 100.0) * math.sin(angle)
        })

    # --- Draw grid lines ---
    for r_factor in [0.25, 0.5, 0.75, 1.0]:
        grid_points = []
        for i in range(6):
            angle = angle_offset + (2 * math.pi / 6) * i
            x = center_x + radius * r_factor * math.cos(angle)
            y = center_y + radius * r_factor * math.sin(angle)
            grid_points.append(f"{x},{y}")
        svg_parts.append(f'<polygon points="{" ".join(grid_points)}" fill="none" class="grid-line" />')
    
    for p in points_data:
        svg_parts.append(f'<line x1="{center_x}" y1="{center_y}" x2="{p["x"]}" y2="{p["y"]}" class="grid-line" />')

    # --- Draw data polygon ---
    data_polygon_points = " ".join([f'{p["data_x"]},{p["data_y"]}' for p in points_data])
    svg_parts.append(f'<polygon points="{data_polygon_points}" class="data-polygon-fill" />')
    svg_parts.append(f'<polygon points="{data_polygon_points}" fill="none" class="data-polygon-stroke" />')

    # --- Draw labels and scores ---
    for p in points_data:
        label_radius_factor = 1.15 # 调整标签距离以防止溢出
        label_x = center_x + radius * label_radius_factor * math.cos(p['angle'])
        label_y = center_y + radius * label_radius_factor * math.sin(p['angle'])
        text_anchor = "middle"
        if p['x'] > center_x + 10: text_anchor = "start"
        if p['x'] < center_x - 10: text_anchor = "end"

        # 优化标签和分数的垂直位移
        dy_label, dy_score = 0, 15
        if text_anchor == 'middle':
            if p['y'] < center_y: # Top point
                dy_label, dy_score = -16, -2
            else: # Bottom point
                dy_label, dy_score = 8, 22
        else: # Side points
            dy_label = 4

        svg_parts.append(f'<text x="{label_x}" y="{label_y + dy_label}" text-anchor="{text_anchor}" class="label-text">{p["label"]}</text>')
        svg_parts.append(f'<text x="{label_x}" y="{label_y + dy_score}" text-anchor="{text_anchor}" class="score-text">({int(p["score"])})</text>')
    
    svg_parts.append('</svg>')
    return "".join(svg_parts)

def generate_core_diagnosis_report_v2(stock_info, daily_df, lhb_df, moneyflow_df, plate_strength_map, backtest_stats, probability, scores):
    """
    生成V2版核心诊断报告，包含六维雷达图和深度分析。
    V2.1: 调整HTML结构以优化移动端显示
    """
    # 1. 生成SVG雷达图
    hexagon_svg = generate_hexagon_svg(scores)

    # 2. 获取其他分析结果用于报告文本
    win_rate = backtest_stats.get('win_rate', 0)
    win_rate_display = f"{win_rate:.1f}%" if isinstance(win_rate, (int, float)) else str(win_rate)
    
    _, _, core_strength_desc = analyze_core_sealing_strength(stock_info)
    _, capital_desc = analyze_capital_game(lhb_df, moneyflow_df)
    _, theme_desc = analyze_theme_lifecycle(stock_info)
    _, morph_premium, morph_desc = analyze_morphology_daily_v3(stock_info, daily_df)
    _, _, popularity_desc = analyze_pv_correlation_daily_v2(stock_info)
    limit_times = stock_info.get('limit_times', 1)
    momentum_desc = f"当前处于{limit_times}连板阶段，市场辨识度高。" if limit_times > 1 else "首次涨停，是潜在的起点。"

    factor_details = {
        '题材驱动': theme_desc,
        '资金结构': capital_desc,
        '封单强度': core_strength_desc,
        '形态溢价': morph_desc,
        '市场人气': popularity_desc,
        '上涨动能': momentum_desc
    }

    # 4. 构建HTML报告 (V2.1 结构调整)
    html = f"""
    <div class='report-section'>
        <h3>第一章：核心诊断报告 (v2.0)</h3>
        
        <div class='v2-metrics-container' style="display: flex; justify-content: center; flex-wrap: wrap; gap: 1rem; margin: 1rem 0;">
            <div class='metric-card'>
                <span class='metric-label'>次日连板潜力</span>
                <span class='metric-value highlight'>{probability:.1f}分</span>
            </div>
            <div class='metric-card'>
                <span class='metric-label'>历史模型可信度</span>
                <span class='metric-value'>{win_rate_display}</span>
            </div>
        </div>

        <div class='v2-chart-container' style="margin: 0 auto; max-width: 320px;">
            {hexagon_svg}
        </div>
        
        <h4 style="margin-top: 1.5rem;">核心六维剖析 (Why):</h4>
        <ul class='factor-list v2'>
    """
    for key, score in scores.items():
        html += f"<li><span class='factor-name'>{key}</span>: <span class='factor-score'>{score:.1f}/100</span>. {factor_details.get(key, '')}</li>"
    
    html += "</ul></div>"
    return html, probability, scores

# "创世纪"分析模块 (作为补充)
def generate_genesis_supplement(stock_info, lhb_df):
    plan = "\n---\n### \"创世纪\"补充分析模块\n"
    # 模块一: 封板质量
    quality_rating = 'B'
    if stock_info.get('amp', 10) < 7: quality_rating = 'A'
    plan += f"\n- **封板质量评估**: {quality_rating}级 (基于日内振幅评估)\n"
    # 模块四: 题材周期
    industry = stock_info.get('industry', '未知')
    plan += f"- **题材周期评估**: {industry}板块 (具体周期需结合板块数据分析)\n"
    # 模块三: 资金博弈
    if not lhb_df.empty:
        buyer_name = lhb_df.iloc[0]['name']
        plan += f"- **资金博弈评估**: {buyer_name}主导买入\n"
    else:
        plan += f"- **资金博弈评估**: 无龙虎榜数据\n"
    return plan

# --- "创世纪"系列分析模块 ---

# 模块一: 封板质量 (模拟版)
def analyze_sealing_quality(stock_info):
    score = 0
    # 封单强度 - 封单额/流通市值
    fd_amount = stock_info.get('fd_amount', 0)
    circ_mv = stock_info.get('circ_mv', 1)
    # 封单单位为万元，市值单位也为万元，直接计算比率
    seal_strength_ratio = (fd_amount / circ_mv) if circ_mv > 0 else 0
    score += min(seal_strength_ratio / 0.03, 1) * 50 # 3%以上算极强
    
    # 封板稳定性 - 振幅反向指标
    amp = stock_info.get('amp', 15) # 假设默认振幅15
    score += max(0, 1 - amp / 20) * 50 # 振幅越大，得分越低
    
    # 评级
    if score > 80: rating = 'S'
    elif score > 60: rating = 'A'
    elif score > 40: rating = 'B'
    else: rating = 'C'
    
    return rating, score

# 模块二: 攻击形态 (模拟版)
def analyze_attack_pattern(stock_info):
    # 此功能需要分时数据，在当前接口下难以精确实现，暂时返回占位符
    return "早盘强攻", "模拟形态，未来可基于分时数据细化"

# 模块三: 资金博弈 (专家增强版)
def analyze_capital_game(lhb_df, moneyflow_df):
    """
    V2: 结合龙虎榜和资金流向数据进行综合分析
    """
    # --- Part 1: 龙虎榜分析 (LHB Analysis) ---
    lhb_status, lhb_desc = "市场合力", "今日未上龙虎榜，或为市场自然合力行为。"
    if lhb_df is not None and not lhb_df.empty:
        # 数据加固
        for col in ['buy_amt', 'sell_amt']:
            if col not in lhb_df.columns: lhb_df[col] = 0
        lhb_df.fillna({'buy_amt': 0, 'sell_amt': 0}, inplace=True)
        
        buyers = lhb_df[lhb_df['buy_amt'] > 0].head(5)
        net_buy = lhb_df['buy_amt'].sum() - lhb_df['sell_amt'].sum()
        
        notable_traders = []
        institutional_buyers = 0

        for _, row in buyers.iterrows():
            broker_name = row['name']
            if "机构专用" in broker_name:
                institutional_buyers += 1
            elif broker_name in GLOBAL_FAMOUS_TRADERS_KB:
                nickname, style = GLOBAL_FAMOUS_TRADERS_KB[broker_name]
                notable_traders.append(f"{nickname}({style})")
        
        if notable_traders:
            lhb_status = f"游资主导({notable_traders[0]})"
            lhb_desc = f"龙虎榜星光熠熠，由{', '.join(notable_traders)}等席位主导。今日榜单净买入{net_buy/10000:.2f}万元。"
        elif institutional_buyers > 0:
            lhb_status = f"{institutional_buyers}家机构买入"
            lhb_desc = f"龙虎榜出现{institutional_buyers}家机构专用席位，合计净买入{net_buy/10000:.2f}万元。"
        else:
            lhb_status = "多方占优" if net_buy > 0 else "多空均衡"
            lhb_desc = f"未发现知名游资或机构席位，为市场资金合力行为。榜单合计净买入{net_buy/10000:.2f}万元。"

    # --- Part 2: 资金流向分析 (Money Flow Analysis) ---
    mf_status, mf_desc = "资金流向均衡", "资金流向数据缺失，无法判断主力动向。"
    if moneyflow_df is not None and not moneyflow_df.empty:
        mf_data = moneyflow_df.iloc[0]
        # 单位: 万元
        net_mf_main = mf_data.get('buy_lg_amount', 0) + mf_data.get('buy_elg_amount', 0) - mf_data.get('sell_lg_amount', 0) - mf_data.get('sell_elg_amount', 0)
        net_mf_retail = mf_data.get('buy_sm_amount', 0) - mf_data.get('sell_sm_amount', 0)

        if net_mf_main > 500: # 主力净流入超过500万
            mf_status = "主力资金大幅流入"
            mf_desc = f"今日主力资金净流入{net_mf_main:.2f}万元，表现为大单和特大单主动买入，散户资金净流出{net_mf_retail:.2f}万元。"
        elif net_mf_main < -500: # 主力净流出超过500万
            mf_status = "主力资金大幅流出"
            mf_desc = f"今日主力资金净流出{net_mf_main:.2f}万元，表现为大单和特大单主动卖出，而散户资金净流入{net_mf_retail:.2f}万元。"
        else:
            mf_status = "多空资金博弈"
            mf_desc = f"今日主力资金净流入{net_mf_main:.2f}万元，散户资金净流入{net_mf_retail:.2f}万元，多空博弈激烈。"

    # --- Part 3: 综合评定 (Final Verdict) ---
    final_status = lhb_status
    if "市场合力" in lhb_status: # 如果龙虎榜无明显特征，则以资金流向为准
        final_status = mf_status

    final_desc = f"【龙虎榜分析】{lhb_desc} \n【资金流向分析】{mf_desc}"

    return final_status, final_desc


# 模块四: 题材周期 (实现版)
def analyze_theme_lifecycle(stock_info):
    industry = stock_info.get('industry', '未知')
    if industry == '未知' or not industry:
        return "未知", "无法确定所属行业"
    
    trade_date = get_latest_trade_date()
    # 1. 获取同行业所有股票
    industry_stocks = ALL_STOCKS_DF[ALL_STOCKS_DF['industry'] == industry]['ts_code'].tolist()
    if not industry_stocks:
         return f"{industry}(未知)", "板块内无其他股票"

    # 2. 获取当日所有涨停股 (Reverted to ths)
    all_limit_up, _ = run_with_timeout(pro.limit_list_d, trade_date=trade_date, limit_type='U', fields=','.join(LIMIT_D_FIELDS))
    if all_limit_up is None or all_limit_up.empty:
        return f"{industry}(冷寂)", "今日市场无涨停股"
    
    # 3. 计算板块内涨停家数
    industry_limit_up = all_limit_up[all_limit_up['ts_code'].isin(industry_stocks)]
    industry_limit_up_count = industry_limit_up.shape[0]
    
    # 4. 判断龙头地位 (简化：板块内第一个涨停)
    is_leader = False
    if not industry_limit_up.empty:
        try:
            first_limit_up_stock = industry_limit_up.sort_values(by='first_time').iloc[0]
            if stock_info['ts_code'] == first_limit_up_stock['ts_code']:
                is_leader = True
        except Exception: # 可能会因为数据问题出错
            pass

    # 5. 定义周期
    status = "萌芽期"
    if industry_limit_up_count > 5: status = "高潮期"
    elif industry_limit_up_count > 2: status = "发酵期"
    
    leader_text = "龙头" if is_leader else "跟风"
    
    return f"{industry}({status})", f"板块内涨停{industry_limit_up_count}家，个股地位:{leader_text}"

# 模块五: 封单核心强度 (新)
def analyze_core_sealing_strength(stock_info):
    # 1. 封单资金强度 (占当天成交额比)
    fd_amount = stock_info.get('fd_amount', 0)  # 封单金额 (元)
    turnover_amount = stock_info.get('amount', 1) # 成交额 (千元)
    
    # 统一单位为元再计算
    turnover_amount_yuan = turnover_amount * 1000
    seal_ratio = (fd_amount / turnover_amount_yuan) * 100 if turnover_amount_yuan > 0 else 0 # as percentage
    
    # 评分逻辑: 假设封单比超过30%为极强，得40分
    seal_ratio_score = min(seal_ratio / 30, 1) * 40

    # 2. 封板速度 (越早越好)
    first_time = stock_info.get('first_time', '14:55:00') # 使用新字段
    try:
        t = datetime.strptime(first_time, '%H:%M:%S').time()
        if t < datetime.strptime('09:45:00', '%H:%M:%S').time(): time_score = 30
        elif t < datetime.strptime('10:30:00', '%H:%M:%S').time(): time_score = 20
        elif t < datetime.strptime('14:00:00', '%H:%M:%S').time(): time_score = 10
        else: time_score = 5
    except (ValueError, TypeError):
        time_score = 5 # default score for bad data

    # 3. 封板稳定性 (开板次数越少越好)
    open_times = stock_info.get('open_times', 0) # 使用新字段
    open_times_score = max(0, 30 - open_times * 10) # 0 opens = 30, 1 open = 20, 2 opens = 10, >=3 opens = 0
    
    total_score = seal_ratio_score + time_score + open_times_score

    if total_score >= 80:
        rating = 'S级 (统治级)'
        desc = f"封单占成交额{seal_ratio:.2f}%，开板{open_times}次。资金锁定牢固，市场合力极强。"
    elif total_score >= 60:
        rating = 'A级 (非常强悍)'
        desc = f"封单占成交额{seal_ratio:.2f}%，开板{open_times}次。买盘意愿明确，稳定性高。"
    elif total_score >= 40:
        rating = 'B级 (中等偏强)'
        desc = f"封单占成交额{seal_ratio:.2f}%，开板{open_times}次。具备一定强度，但需警惕分歧。"
    else:
        rating = 'C级 (强度较弱)'
        desc = f"封单占成交额{seal_ratio:.2f}%，开板{open_times}次。封板强度不足，存在较大不确定性。"

    return rating, total_score, desc

# --- "分时攻击基因测序" 模块 (日线增强版 V2) ---

def analyze_attack_entropy_daily_v2(stock_info):
    """攻击波能量熵 (日线增强版)"""
    # 维度1: 振幅 (40分) - 振幅越小，攻击越流畅
    amp = stock_info.get('amp', 15)
    if amp is None or (isinstance(amp, float) and math.isnan(amp)): amp = 15
    amp_score = max(0, 40 * (1 - amp / 20)) # 20%振幅为0分

    # 维度2: 换手率 (40分) - 换手率在合理区间内得分高
    turnover_rate = stock_info.get('turnover_ratio', 5) # 使用新字段
    if turnover_rate is None or (isinstance(turnover_rate, float) and math.isnan(turnover_rate)): turnover_rate = 5
    if turnover_rate < 3:
        turnover_score = 20 + turnover_rate * 5 # 低换手，可能是惜售或无关注
    elif turnover_rate < 15:
        turnover_score = 40 # 理想的换手区间
    else:
        turnover_score = max(10, 40 - (turnover_rate - 15) * 2) # 过高换手，分歧加大

    # 维度3: 开板次数 (20分)
    open_times = stock_info.get('open_times', 0) # 使用新字段
    open_score = max(0, 20 - open_times * 10) # 0次=20, 1次=10, >=2次=0

    total_score = amp_score + turnover_score + open_score
    
    if total_score > 85:
        rating = "脉冲攻击 (S)"
        desc = f"振幅{amp:.1f}%,换手{turnover_rate:.1f}%,开板{open_times}次。攻击流畅，市场合力强。"
    elif total_score > 60:
        rating = "震荡攻击 (A)"
        desc = f"振幅{amp:.1f}%,换手{turnover_rate:.1f}%,开板{open_times}次。存在分歧但多头占优。"
    else:
        rating = "犹豫攻击 (B)"
        desc = f"振幅{amp:.1f}%,换手{turnover_rate:.1f}%,开板{open_times}次。拉升犹豫，过程反复。"
    
    return rating, total_score, desc

def analyze_pv_correlation_daily_v2(stock_info):
    """量价关系匹配度 (日线增强版)"""
    vol_ratio = stock_info.get('volume_ratio', 1)
    turnover_rate = stock_info.get('turnover_ratio', 5) # 使用新字段

    if vol_ratio is None or (isinstance(vol_ratio, float) and math.isnan(vol_ratio)): vol_ratio = 1
    if turnover_rate is None or (isinstance(turnover_rate, float) and math.isnan(turnover_rate)): turnover_rate = 5
    
    if vol_ratio > 2.5 and turnover_rate > 5:
        rating = "完美匹配 (A)"
        desc = f"量比({vol_ratio:.2f})与换手率({turnover_rate:.2f}%)双高，价涨量增，攻击意愿真实。"
    elif vol_ratio > 1.5 or turnover_rate > 3:
        rating = "基本匹配 (B)"
        desc = f"量比({vol_ratio:.2f})与换手率({turnover_rate:.2f}%)至少其一活跃，量价配合度尚可。"
    else:
        rating = "量能不济 (C)"
        desc = f"量比({vol_ratio:.2f})与换手率({turnover_rate:.2f}%)双低，可能为缩量虚拉。"
        
    return rating, vol_ratio, desc

def analyze_morphology_daily_v3(stock_info, daily_df):
    """形态学智能归类 (V3 - 多维历史情景版)"""
    try:
        o, h, l, c = stock_info.get('open'), stock_info.get('high'), stock_info.get('low'), stock_info.get('close')
        trade_date = stock_info.get('trade_date')
        turnover = stock_info.get('turnover_ratio', 5)

        if not all([o, h, l, c, trade_date]):
            return "数据缺失", "N/A", "获取日线行情或日期失败，无法分析。"

        # --- 引入历史坐标 ---
        previous_days = daily_df[daily_df['trade_date'] < trade_date].copy()
        
        # 1. 历史新高突破 (最优先)
        if not previous_days.empty:
            recent_60_days = previous_days.head(60)
            if not recent_60_days.empty and h > recent_60_days['high'].max():
                return "突破60日新高", "历史溢价极高", f"创下近60日新高({h:.2f})，上方无套牢盘，开启新空间。"

        # 2. 强势反包形态
        if len(previous_days) >= 1:
            yesterday = previous_days.iloc[0]
            # 昨天是阴线, 今天是阳线, 且今天实体完全覆盖昨天实体
            if yesterday['close'] < yesterday['open'] and c > o and c > yesterday['open'] and o < yesterday['close']:
                 return "阳线反包", "历史溢价很高", "属强势反转信号，多头力量完全压制空头。"

        # --- 单日K线分析 ---
        k_length = h - l
        if k_length == 0:
            return "一字涨停", "历史溢价极高", "市场极度看好，无卖盘，最强形态。"

        # K线内在强度指标
        intrinsic_strength = (c - o) / k_length

        if intrinsic_strength > 0.95: # 接近光头光脚
             return "光头光脚阳线", "历史溢价非常高", "从开盘价一路涨到收盘，内在强度极高。"
        
        if o == c and l < o:
             return "T字涨停", "历史溢价很高", "开盘后曾被砸开但迅速封回，显示强大承接力。"

        if intrinsic_strength > 0.7 and turnover > 10:
             return "高换手强实体", "历史溢价较高", f"换手率达{turnover:.1f}%，实体饱满，充分换手后一致看多。"

        upper_shadow = h - c
        if upper_shadow / k_length > 0.5:
             return "长上影烂板", "历史溢价较低", "封板意愿不坚决，遭遇巨大抛压，次日风险高。"

        return "普通实体板", "历史溢价中等", f"标准的涨停形态，内在强度({intrinsic_strength:.2f})，无明显特征。"
    except Exception as e:
        return "分析出错", "N/A", str(e)


def generate_attack_dna_report(analyses):
    """生成分时攻击基因测序报告的HTML"""
    entropy_rating, _, entropy_desc = analyses['entropy']
    pv_rating, _, pv_desc = analyses['pv_corr']
    morph_rating, morph_premium, morph_desc = analyses['morphology']
    
    html = f"""
    <div class='report-section dna-report'>
        <h3>分时攻击基因测序</h3>
        <div class='dna-grid'>
            <div class='dna-card'>
                <h4>攻击波能量熵</h4>
                <div class='dna-value highlight'>{entropy_rating}</div>
                <p class='dna-desc'>{entropy_desc}</p>
            </div>
            <div class='dna-card'>
                <h4>量价关系匹配度</h4>
                <div class='dna-value'>{pv_rating}</div>
                <p class='dna-desc'>{pv_desc}</p>
            </div>
            <div class='dna-card'>
                <h4>形态学智能归类</h4>
                <div class='dna-value'>{morph_rating}</div>
                <p class='dna-desc'>{morph_desc} <span class='premium-note'>{morph_premium}</span></p>
            </div>
        </div>
    </div>
    """
    return html

# --- 超级预案生成器 (创世纪版) ---
def generate_genesis_op_plan(stock_info, analyses):
    # 从analyses字典中获取各项分析结果
    quality_rating, quality_score = analyses['quality']
    attack_pattern, _ = analyses['attack']
    capital_game, _ = analyses['capital']
    theme_status, theme_desc = analyses['theme']
    core_strength_rating, _, core_strength_desc = analyses['core_strength']

    # 最终评级
    theme_weight = 1
    if "高潮期" in theme_status: theme_weight = 5
    elif "发酵期" in theme_status: theme_weight = 3
    final_score = quality_score * 0.6 + theme_weight * 8 # 题材权重
    if final_score > 80: final_rating = 'A (逻辑闭环)'
    elif final_score > 65: final_rating = 'B+ (逻辑强化)'
    else: final_rating = 'B (存在博弈价值)'
    
    # HTML结构化输出
    plan = f"""
    <div class='report-section genesis-report'>
        <div class='metric-grid'>
             <div class='metric-card'>
                <span class='metric-label'>综合评定</span>
                <span class='metric-value highlight'>{final_rating}</span>
            </div>
            <div class='metric-card'>
                <span class='metric-label'>封板质量分</span>
                <span class='metric-value'>{quality_score:.0f}</span>
            </div>
        </div>
        <ul class='factor-list'>
            <li><span class='factor-name'>封单核心强度</span>: <span class='factor-score highlight'>{core_strength_rating}</span>. {core_strength_desc}</li>
            <li><span class='factor-name'>核心驱动</span>: 此股为 <strong>{theme_status}</strong> 核心标的，{theme_desc}。</li>
            <li><span class='factor-name'>攻击模式</span>: 形态判定为 <strong>{attack_pattern}</strong>，主力资金呈现 <strong>{capital_game}</strong> 格局。</li>
        </ul>
        <div class='decision-suggestion'>
            <h4>决策建议</h4>
            <p>系统预测次日存在较高溢价概率。建议依据 <strong>{final_rating}</strong> 评级进行决策，并密切关注题材板块的发酵强度作为盘中修正依据。</p>
        </div>
    </div>
    """
    return plan


def generate_pdf_report(stock_info, analyses, backtest_data, backtest_stats):
    """使用ReportLab生成PDF报告"""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    
    styles = getSampleStyleSheet()
    
    # 检查'Songti'字体是否已注册并设置样式
    font_name = 'Helvetica' # 默认字体
    if 'Songti' in pdfmetrics.getRegisteredFontNames():
        font_name = 'Songti'
        print("Using 'Songti' font for PDF report.")
    else:
        print("Warning: 'Songti' font not registered. PDF report may have display issues with Chinese characters.")

    p_style = ParagraphStyle(name='Normal', fontName=font_name, fontSize=10, leading=14)
    h1_style = ParagraphStyle(name='h1', fontName=font_name, fontSize=18, leading=22, spaceAfter=12)
    h2_style = ParagraphStyle(name='h2', fontName=font_name, fontSize=14, leading=18, spaceBefore=12, spaceAfter=6)
    h3_style = ParagraphStyle(name='h3', fontName=font_name, fontSize=12, leading=14, spaceBefore=10, spaceAfter=4)
    
    # --- 报告标题 ---
    title_text = f"个股深度分析报告: {stock_info.get('name')} ({stock_info.get('ts_code')})"
    story = []
    story.append(Paragraph(title_text, h1_style))
    story.append(Spacer(1, 12))

    # --- 核心诊断报告 ---
    story.append(Paragraph("第一章：核心诊断报告", h2_style))
    prob, scores = analyses['v6_prob_scores']
    story.append(Paragraph(f"<b>次日连板潜力:</b> {prob:.1f}分", p_style))
    story.append(Paragraph(f"<b>历史模型可信度:</b> {backtest_stats.get('win_rate', 'N/A')}%", p_style))
    story.append(Spacer(1, 12))
    
    story.append(Paragraph("核心六维剖析:", h3_style))
    _, _, core_strength_desc = analyses['core_strength']
    _, capital_desc = analyses['capital']
    _, theme_desc = analyses['theme']
    _, morph_premium, morph_desc = analyses['morphology']
    _, _, popularity_desc = analyses['pv_corr']
    limit_times = stock_info.get('limit_times', 1)
    momentum_desc = f"当前处于{limit_times}连板阶段，市场辨识度高。" if limit_times > 1 else "首次涨停，是潜在的起点。"
    factor_details = {
        '题材驱动': theme_desc, '资金结构': capital_desc, '封单强度': core_strength_desc,
        '形态溢价': morph_desc, '市场人气': popularity_desc, '上涨动能': momentum_desc
    }
    for key, score in scores.items():
        story.append(Paragraph(f"<b>{key} ({score:.1f}/100):</b> {factor_details.get(key, '')}", p_style))
    story.append(Spacer(1, 12))

    # --- S级操盘预案 ---
    story.append(Paragraph("第二章：情景化操盘预案", h2_style))
    pos_ratio = 0
    if prob > 85: pos_ratio = 0.3
    elif prob > 70: pos_ratio = 0.15
    if pos_ratio > 0:
        story.append(Paragraph(f"<b>策略等级:</b> 积极出击", p_style))
        story.append(Paragraph(f"<b>建议仓位:</b> {pos_ratio*100:.0f}%", p_style))
        mode = "连板接力" if stock_info.get('limit_times', 1) > 1 else "首板挖掘"
        story.append(Paragraph(f"<b>买入点研判 ({mode}):</b>", h3_style))
        story.append(Paragraph('若次日大幅高开(>5%)，观察换手后能否继续封板，可在回封瞬间介入；若平开或小幅高开，关注承接力度，可在放量突破分时均线时跟随。' if mode == '连板接力' else '次日若高开，回踩不破分时均线是介入点；若竞价不及预期，需等待盘中出现明确的攻击波形再做决策。', p_style))
        story.append(Paragraph(f"<b>卖出(止盈)策略:</b>", h3_style))
        story.append(Paragraph(f"基于 {backtest_stats.get('avg_premium', 0):.2f}% 的历史平均溢价进行决策。若快速冲高超过均值可分批止盈，若不及预期应果断清仓。", p_style))
    else:
        story.append(Paragraph("<b>策略等级:</b> 谨慎观察 (综合评分未达出击标准)", p_style))
    story.append(Spacer(1, 12))

    # --- 历史回测统计 ---
    story.append(Paragraph("第三章：历史股性统计", h2_style))
    stats_text = f"""
    <b>历史涨停次数:</b> {backtest_stats.get('count', 'N/A')}<br/>
    <b>次日上涨概率:</b> {backtest_stats.get('win_rate', 'N/A'):.1f}%<br/>
    <b>次日平均涨幅:</b> {backtest_stats.get('avg_premium', 'N/A'):.2f}%<br/>
    <b>盈亏比:</b> {backtest_stats.get('profit_loss_ratio', 'N/A'):.2f}
    """
    story.append(Paragraph(stats_text, p_style))
    story.append(Spacer(1, 12))
    
    if backtest_data:
        story.append(Paragraph("回测详细流水:", h3_style))
        table_data = [['涨停日期', '次日实际表现', '次日振幅']]
        for b in backtest_data:
            table_data.append([b['date'], b['actual_outcome'], b['amplitude']])
        
        table_style = TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.grey),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, -1), font_name), # 确保表头使用中文字体
            ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
            ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ('FONTNAME', (0, 1), (-1, -1), font_name) # 确保表格内容使用中文字体
        ])
        
        t = Table(table_data)
        t.setStyle(table_style)
        story.append(t)

    doc.build(story)
    buffer.seek(0)
    return buffer


# --- 数据获取与缓存 ---
def fetch_and_calculate_data():
    """后台运行的数据获取和计算任务"""
    
    JOB_STATE['is_running'] = True
    JOB_STATE['progress'] = 0
    JOB_STATE['message'] = '任务已开始，正在初始化...'
    
    try:
        trade_date = get_latest_trade_date()

        # 1. 获取最强板块数据
        plate_df, _ = run_with_timeout(pro.limit_cpt_list, trade_date=trade_date)
        plate_strength_map = {}
        if plate_df is not None and not plate_df.empty:
            if 'rank' in plate_df.columns and 'up_nums' in plate_df.columns:
                plate_df['rank'] = pd.to_numeric(plate_df['rank'], errors='coerce')
                plate_df['up_nums'] = pd.to_numeric(plate_df['up_nums'], errors='coerce')
                plate_df.dropna(subset=['rank', 'up_nums'], inplace=True)
                
                if not plate_df.empty:
                    plate_df['rank'] = plate_df['rank'].astype(int)
                    plate_df['up_nums'] = plate_df['up_nums'].astype(int)
                    for _, row in plate_df.iterrows():
                        plate_strength_map[row['name']] = {'rank': row['rank'], 'up_nums': row['up_nums']}
        
        JOB_STATE['message'] = '板块数据加载完毕，正在获取涨停列表...'
        # 2. 获取涨停数据
        limit_up_df, _ = run_with_timeout(
            pro.limit_list_d,
            trade_date=trade_date, 
            limit_type='U',
            fields=','.join(LIMIT_D_FIELDS)
        )

        if _ or limit_up_df is None or limit_up_df.empty:
            JOB_STATE['message'] = f"未找到涨停数据或API出错: {_}"
            with open(CACHE_FILE, 'w', encoding='utf-8') as f:
                json.dump({'timestamp': datetime.now().isoformat(), 'trade_date': trade_date, 'data': []}, f, ensure_ascii=False, indent=4)
            return

        # 为列表计算概率 (这是一个耗时操作)
        all_stocks_data = []
        JOB_STATE['total'] = len(limit_up_df)

        for idx, row in limit_up_df.iterrows():
            ts_code = row['ts_code']
            JOB_STATE['progress'] = idx + 1
            JOB_STATE['message'] = f"正在计算 {ts_code} ({JOB_STATE['progress']}/{JOB_STATE['total']})"
            
            # 为V6模型获取额外数据
            daily_df = get_daily_data_with_cache(ts_code)
            lhb_df, _ = run_with_timeout(pro.top_list, trade_date=trade_date, ts_code=ts_code)
            if lhb_df is None: lhb_df = pd.DataFrame()
            moneyflow_df, _ = run_with_timeout(pro.moneyflow, trade_date=trade_date, ts_code=ts_code)
            if moneyflow_df is None: moneyflow_df = pd.DataFrame()
            
            row_dict = row.to_dict()
            daily_basic_df, _ = run_with_timeout(pro.daily_basic, trade_date=trade_date, ts_code=ts_code)
            if daily_basic_df is not None and not daily_basic_df.empty: 
                row_dict.update(daily_basic_df.iloc[0].to_dict())

            # 使用V6模型计算
            prob, _ = calculate_probability_v6(row_dict, daily_df, lhb_df, moneyflow_df, plate_strength_map)
            
            reason = f"{row.get('limit_times', 'N/A')}连板, {row.get('industry', '无题材描述')}"
            all_stocks_data.append({
                'name': row['name'],
                'code': ts_code,
                'probability': prob,
                'reason': reason
            })
        
        # 按概率排序
        sorted_data = sorted(all_stocks_data, key=lambda x: x['probability'], reverse=True)
        JOB_STATE['message'] = '所有数据计算完毕，正在写入缓存...'
        with open(CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'timestamp': datetime.now().isoformat(), 'trade_date': trade_date, 'data': sorted_data}, f, ensure_ascii=False, indent=4)
        print(f"Data for {trade_date} cached successfully.")

    except Exception as e:
        JOB_STATE['message'] = f"任务发生严重错误: {e}"
        traceback.print_exc()
    finally:
        JOB_STATE['is_running'] = False
        JOB_STATE['message'] = f"任务已于 {datetime.now().strftime('%H:%M:%S')} 结束。"


@app.route('/api/todays_candidates', methods=['GET'])
def get_todays_candidates():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, 'r', encoding='utf-8') as f:
            cache = json.load(f)
        
        # 即使有缓存，也检查日期，除非任务正在运行
        if cache.get('trade_date') == get_latest_trade_date() or JOB_STATE['is_running']:
            return jsonify(cache)
    
    # 如果缓存无效或不存在，返回任务状态
    return jsonify({"error": "Data not ready", "job_state": JOB_STATE})

@app.route('/api/start_data_job', methods=['POST'])
def start_data_job():
    if JOB_STATE['is_running']:
        return jsonify({"success": False, "message": "任务已经在运行中。"}), 400
    
    executor.submit(fetch_and_calculate_data)
    return jsonify({"success": True, "message": "数据加载任务已在后台启动。"})

@app.route('/api/job_status', methods=['GET'])
def get_job_status():
    return jsonify(JOB_STATE)


# --- 终极API ---
@app.route('/api/stock_analysis/<string:stock_code_input>', methods=['GET'])
def get_stock_analysis(stock_code_input):
    try:
        ts_code = get_ts_code(stock_code_input)
        trade_date = get_latest_trade_date()
        if not ts_code: return jsonify({"success": False, "error": "无效代码"})
        
        # --- 0. 获取最强板块数据 (为V5模型准备) ---
        plate_df, _ = run_with_timeout(pro.limit_cpt_list, trade_date=trade_date)
        plate_strength_map = {}
        if plate_df is not None and not plate_df.empty:
            # 健壮性修复：确保关键列存在
            if 'rank' in plate_df.columns and 'up_nums' in plate_df.columns:
                plate_df['rank'] = pd.to_numeric(plate_df['rank'], errors='coerce')
                plate_df['up_nums'] = pd.to_numeric(plate_df['up_nums'], errors='coerce')
                plate_df.dropna(subset=['rank', 'up_nums'], inplace=True)

                if not plate_df.empty:
                    plate_df['rank'] = plate_df['rank'].astype(int)
                    plate_df['up_nums'] = plate_df['up_nums'].astype(int)
                    for _, row in plate_df.iterrows():
                        plate_strength_map[row['name']] = {'rank': row['rank'], 'up_nums': row['up_nums']}
                
                print(f"Loaded {len(plate_strength_map)} strong plates for {trade_date}.")
            else:
                 print(f"Warning: Plate data for {trade_date} is missing 'rank' or 'up_nums' columns.")
        
        # --- 1. 核心数据获取 (重构逻辑) ---
        stock_info = {}

        # 1a. 基础信息
        stock_basic_info = ALL_STOCKS_DF[ALL_STOCKS_DF['ts_code'] == ts_code]
        if stock_basic_info.empty:
            return jsonify({"success": False, "error": f"代码 {ts_code} 不存在于基础股票列表中"})
        stock_info.update(stock_basic_info.iloc[0].to_dict())

        # 1b. 通用日线和指标数据
        daily_basic_df, _ = run_with_timeout(pro.daily_basic, trade_date=trade_date, ts_code=ts_code)
        single_day_df, _ = run_with_timeout(pro.daily, ts_code=ts_code, start_date=trade_date, end_date=trade_date)
        
        if single_day_df is None or single_day_df.empty:
            return jsonify({"success": False, "error": f"无法获取 {ts_code} 在 {trade_date} 的日线数据"})
        
        stock_info.update(single_day_df.iloc[0].to_dict())
        if daily_basic_df is not None and not daily_basic_df.empty:
            stock_info.update(daily_basic_df.iloc[0].to_dict())

        # 1c. (可选) 获取精确的涨停数据
        is_limit_up = stock_info.get('pct_chg', 0) > 9.8
        if is_limit_up:
            limit_up_df, _ = run_with_timeout(
                pro.limit_list_d, 
                trade_date=trade_date, 
                ts_code=ts_code, 
                limit_type='U',
                fields=','.join(LIMIT_D_FIELDS)
            )
            if limit_up_df is not None and not limit_up_df.empty:
                # 使用涨停数据覆盖，因为它更精确 (例如 first_time, open_times)
                stock_info.update(limit_up_df.iloc[0].to_dict())

        # --- 2. 高可靠性辅助数据获取 ---
        lhb_df, _ = run_with_timeout(pro.top_list, trade_date=trade_date, ts_code=ts_code)
        moneyflow_df, _ = run_with_timeout(pro.moneyflow, trade_date=trade_date, ts_code=ts_code)
        
        # --- 3. 数据整合与兼容性处理 ---
        # 统一字段名, 为下游函数提供默认值
        stock_info['circ_mv'] = stock_info.get('float_mv', 1) 
        stock_info['open_num'] = stock_info.get('open_times', 0)
        stock_info['turnover_rate'] = stock_info.get('turnover_ratio', 0)
        stock_info['first_lu_time'] = stock_info.get('first_time', '15:00:00')

        # --- "分时攻击基因测序" (日线增强版V3) ---
        daily_df = get_daily_data_with_cache(ts_code)
        
        dna_analyses = {
            'entropy': analyze_attack_entropy_daily_v2(stock_info),
            'pv_corr': analyze_pv_correlation_daily_v2(stock_info),
            'morphology': analyze_morphology_daily_v3(stock_info, daily_df)
        }
        attack_dna_report = generate_attack_dna_report(dna_analyses)
        
        # --- 原有模型计算 ---
        # 连板次数现在直接从接口获取或手动计算
        # 如果是涨停，优先使用接口返回的 limit_times，否则计算
        if 'limit_times' not in stock_info:
             stock_info['limit_times'] = calculate_limit_times(daily_df, trade_date) if is_limit_up else 0
        
        backtest_data, backtest_stats, backtest_error = get_backtest_data_v3(daily_df)
        if lhb_df is None: lhb_df = pd.DataFrame()
        if moneyflow_df is None: moneyflow_df = pd.DataFrame()
        
        # --- V6核心模型计算 ---
        new_probability, scores = calculate_probability_v6(stock_info, daily_df, lhb_df, moneyflow_df, plate_strength_map)

        # --- V2 核心诊断报告 ---
        core_diagnosis_html, _, _ = generate_core_diagnosis_report_v2(stock_info, daily_df, lhb_df, moneyflow_df, plate_strength_map, backtest_stats, new_probability, scores)

        # --- V3 超级操盘预案 (复用旧版，但使用新概率) ---
        # 为了复用旧的操盘建议，我们需要模拟旧的scores格式
        scores_v3_mock = {'f1_score': scores.get('市场人气',0), 'f2_score': scores.get('封单强度',0), 'f3_score': scores.get('上涨动能',0)}
        super_op_plan = generate_super_op_plan(stock_info, new_probability, scores_v3_mock, backtest_stats)
        
        # 将V3报告的第二章拼接在V2报告后面
        if "<h3>第二章：情景化操盘预案</h3>" in super_op_plan:
            plan_part_2 = super_op_plan.split("<h3>第二章：情景化操盘预案</h3>")[1]
            final_plan = core_diagnosis_html + "<h3>第二章：情景化操盘预案</h3>" + plan_part_2
        else:
            final_plan = core_diagnosis_html + super_op_plan # Fallback
        
        # --- 5. Generate Realtime Snapshot ---
        realtime_snapshot_html = generate_realtime_snapshot_html(stock_info)
        
        analyses = {
            'quality': analyze_sealing_quality(stock_info),
            'attack': analyze_attack_pattern(stock_info),
            'capital': analyze_capital_game(lhb_df, moneyflow_df),
            'theme': analyze_theme_lifecycle(stock_info),
            'core_strength': analyze_core_sealing_strength(stock_info),
            'v6_prob_scores': (new_probability, scores) # 为PDF报告准备数据
        }
        genesis_op_plan = generate_genesis_op_plan(stock_info, analyses)
        
        # --- 4. 终极融合 (加入新模块) ---
        final_data = {
            "name": stock_info.get('name', ''), "code": ts_code,
            "super_op_plan": realtime_snapshot_html + final_plan + '<hr><h3>"创世纪"决策预案</h3>' + genesis_op_plan + attack_dna_report,
            "backtest": backtest_data,
            "backtest_stats": backtest_stats,
            "error_info": backtest_error,
            # 将生成PDF所需的核心数据也返回
            "pdf_data": {
                "stock_info": stock_info,
                "analyses": {
                    'quality': analyses['quality'],
                    'attack': analyses['attack'],
                    'capital': analyses['capital'],
                    'theme': analyses['theme'],
                    'core_strength': analyses['core_strength'],
                    'morphology': dna_analyses['morphology'],
                    'pv_corr': dna_analyses['pv_corr'],
                    'v6_prob_scores': analyses['v6_prob_scores']
                 },
                "backtest_stats": backtest_stats
            }
        }
        return jsonify({"success": True, "data": final_data})

    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)})


def generate_realtime_snapshot_html(stock_info):
    """生成一个包含核心实时指标的HTML模块"""
    is_limit_up = stock_info.get('pct_chg', 0) > 9.8
    
    # 核心指标
    latest_price = f"{stock_info.get('close', 0):.2f}"
    pct_chg = stock_info.get('pct_chg', 0)
    pct_chg_display = f"{pct_chg:.2f}%"
    pct_chg_class = 'positive' if pct_chg > 0 else 'negative' if pct_chg < 0 else 'neutral'
    
    concepts = stock_info.get('industry', '未知题材')
    limit_times = stock_info.get('limit_times', 0)
    
    html = f"""
    <div class="report-section snapshot-section">
        <h3>实时快照 ({stock_info.get('trade_date')})</h3>
        <div class="snapshot-grid">
            <div class="snapshot-card">
                <span class="snapshot-label">最新价</span>
                <span class="snapshot-value price-{pct_chg_class}">{latest_price}</span>
            </div>
            <div class="snapshot-card">
                <span class="snapshot-label">涨跌幅</span>
                <span class="snapshot-value percent-{pct_chg_class}">{pct_chg_display}</span>
            </div>
    """
    
    if is_limit_up:
        fd_amount = stock_info.get('fd_amount', 0) # 封单金额 (元)
        turnover_amount = stock_info.get('amount', 1) # 成交额 (千元)
        
        # 统一单位为元再计算
        turnover_amount_yuan = turnover_amount * 1000
        seal_ratio = (fd_amount / turnover_amount_yuan * 100) if turnover_amount_yuan > 0 else 0
        fd_amount_wan = fd_amount / 10000
        
        html += f"""
            <div class="snapshot-card">
                <span class="snapshot-label">核心题材</span>
                <span class="snapshot-value small">{concepts}</span>
            </div>
            <div class="snapshot-card">
                <span class="snapshot-label">连板高度</span>
                <span class="snapshot-value">{limit_times}</span>
            </div>
            <div class="snapshot-card">
                <span class="snapshot-label">封单金额(万元)</span>
                <span class="snapshot-value">{fd_amount_wan:,.0f}</span>
            </div>
            <div class="snapshot-card">
                <span class="snapshot-label">封单占成交额比</span>
                <span class="snapshot-value">{seal_ratio:.2f}%</span>
            </div>
        """
    else:
        html += f"""
            <div class="snapshot-card wide">
                <span class="snapshot-label">核心题材</span>
                <span class="snapshot-value small">{concepts}</span>
            </div>
        """

    html += "</div></div>"
    return html


@app.route('/api/download_pdf/<string:stock_code_input>', methods=['GET'])
def download_pdf(stock_code_input):
    try:
        ts_code = get_ts_code(stock_code_input)
        if not ts_code: return "Invalid stock code", 400

        # --- 复用核心分析逻辑，获取数据 ---
        trade_date = get_latest_trade_date()
        plate_df, _ = run_with_timeout(pro.limit_cpt_list, trade_date=trade_date)
        plate_strength_map = {}
        if plate_df is not None:
             for _, row in plate_df.iterrows():
                plate_strength_map[row['name']] = {'rank': row.get('rank', 99), 'up_nums': row.get('up_nums', 0)}
        
        limit_up_df, _ = run_with_timeout(pro.limit_list_d, trade_date=trade_date, ts_code=ts_code, limit_type='U', fields=','.join(LIMIT_D_FIELDS))
        if limit_up_df is None or limit_up_df.empty:
            return "Stock not in limit-up list for the date.", 404
        stock_info = limit_up_df.iloc[0].to_dict()

        daily_basic_df, _ = run_with_timeout(pro.daily_basic, trade_date=trade_date, ts_code=ts_code)
        if daily_basic_df is not None: stock_info.update(daily_basic_df.iloc[0].to_dict())

        daily_df = get_daily_data_with_cache(ts_code)
        lhb_df, _ = run_with_timeout(pro.top_list, trade_date=trade_date, ts_code=ts_code)
        if lhb_df is None: lhb_df = pd.DataFrame()
        moneyflow_df, _ = run_with_timeout(pro.moneyflow, trade_date=trade_date, ts_code=ts_code)
        if moneyflow_df is None: moneyflow_df = pd.DataFrame()

        stock_info['limit_times'] = stock_info.get('limit_times', 1)
        
        # --- 核心计算 ---
        new_probability, scores = calculate_probability_v6(stock_info, daily_df, lhb_df, moneyflow_df, plate_strength_map)
        backtest_data, backtest_stats, backtest_error = get_backtest_data_v3(daily_df)
        
        # 重新运行所有分析模块以获取完整数据, 修复KeyError
        analyses = {
            'capital': analyze_capital_game(lhb_df, moneyflow_df),
            'theme': analyze_theme_lifecycle(stock_info),
            'core_strength': analyze_core_sealing_strength(stock_info),
            'morphology': analyze_morphology_daily_v3(stock_info, daily_df),
            'pv_corr': analyze_pv_correlation_daily_v2(stock_info),
            'v6_prob_scores': (new_probability, scores)
        }

        # --- 生成PDF ---
        from reportlab.lib.styles import ParagraphStyle
        pdf_buffer = generate_pdf_report(stock_info, analyses, backtest_data, backtest_stats)
        
        return send_file(
            pdf_buffer,
            as_attachment=True,
            download_name=f"{ts_code}_{stock_info.get('name', '')}_analysis_{trade_date}.pdf",
            mimetype='application/pdf'
        )
    except Exception as e:
        traceback.print_exc()
        return f"Error generating PDF: {e}", 500


# --- 数据获取与处理函数 (重写) ---

def get_daily_data_with_cache(stock_code):
    """
    获取单只股票近一年的日线数据，并实现当日缓存。
    这是所有需要日线数据的分析函数的数据来源。
    """
    cache_file_path = os.path.join(CACHE_DIR, f"{stock_code}.csv")
    today_str = datetime.now().strftime('%Y%m%d')
    daily_df = None

    if os.path.exists(cache_file_path):
        file_mod_date = datetime.fromtimestamp(os.path.getmtime(cache_file_path)).strftime('%Y%m%d')
        if file_mod_date == today_str:
            print(f"Reading daily data for {stock_code} from CACHE.")
            try:
                daily_df = pd.read_csv(cache_file_path, dtype={'trade_date': str})
            except Exception as e:
                print(f"Error reading cache for {stock_code}: {e}")
                daily_df = None

    if daily_df is None:
        print(f"Fetching daily data for {stock_code} from API.")
        end_date = today_str
        start_date = (datetime.now() - timedelta(days=400)).strftime('%Y%m%d')
        # 使用带超时的API调用
        daily_df, _ = run_with_timeout(
            pro.daily, 
            ts_code=stock_code, 
            start_date=start_date, 
            end_date=end_date, 
            fields='ts_code,trade_date,open,high,low,close,pre_close,pct_chg'
        )
        if daily_df is not None and not daily_df.empty:
            daily_df.to_csv(cache_file_path, index=False)
            
    return daily_df

def calculate_limit_times(daily_df, trade_date):
    """
    基于传入的日线数据DataFrame计算连板次数。这是一个纯计算函数。
    """
    if daily_df is None or daily_df.empty:
        return 0

    # 健壮性修复：确保 trade_date 列为字符串类型以进行正确的日期比较
    daily_df['trade_date'] = daily_df['trade_date'].astype(str)
        
    stock_daily = daily_df[daily_df['trade_date'] <= trade_date].sort_values(by='trade_date', ascending=False)
    count = 0
    for _, row in stock_daily.iterrows():
        if row['pct_chg'] > 9.8:
            count += 1
        else:
            break
    return count

def get_ts_code(code_input):
    if not isinstance(code_input, str) or not code_input: return None
    code_input = code_input.strip().upper()
    if '.' in code_input: return code_input
    if code_input.isdigit() and not ALL_STOCKS_DF.empty:
        stock_info = ALL_STOCKS_DF[ALL_STOCKS_DF['symbol'] == code_input]
        return stock_info.iloc[0]['ts_code'] if not stock_info.empty else None
    # 增加按名称直接查找
    if not ALL_STOCKS_DF.empty:
        stock_info = ALL_STOCKS_DF[ALL_STOCKS_DF['name'] == code_input]
        return stock_info.iloc[0]['ts_code'] if not stock_info.empty else None
    return None

def get_latest_trade_date():
    """
    根据当前时间智能判断应分析的交易日。
    V6.1: 盘中及盘后获取当天数据，盘前获取上一个交易日数据。
    """
    now = datetime.now()
    today_str = now.strftime('%Y%m%d')

    try:
        # 1. 获取到今天为止的交易日历
        trade_cal, err = run_with_timeout(pro.trade_cal, exchange='', is_open='1', end_date=today_str)
        if err or trade_cal is None or trade_cal.empty:
            print(f"Warning: Could not fetch trade calendar, falling back to simple logic. Error: {err}")
            # Fallback: 盘后用当天，否则用昨天
            return today_str if now.hour >= 15 else (now - timedelta(days=1)).strftime('%Y%m%d')

        # 2. 获取降序排列的日期列表
        cal_dates = trade_cal.sort_values(by='cal_date', ascending=False)['cal_date'].tolist()
        most_recent_trade_day = cal_dates[0]

        # 3. 核心逻辑:
        # 如果最近的交易日不是今天，说明今天是休市日，直接用最近的交易日
        if most_recent_trade_day != today_str:
            print(f"Logic: Today is not a trading day. Using most recent trade date: {most_recent_trade_day}")
            return most_recent_trade_day
        
        # 如果今天是交易日，根据时间判断
        # 盘前(e.g. before 9:15)用昨天数据，盘中和盘后用今天数据
        if now.time() < datetime.strptime('09:15', '%H:%M').time():
            # 盘前
            if len(cal_dates) < 2:
                # 几乎不可能发生，但作为保护
                print(f"Logic: Today is a trading day (pre-market), but no previous day in calendar. Using today: {most_recent_trade_day}")
                return most_recent_trade_day 
            previous_trade_day = cal_dates[1]
            print(f"Logic: Today is a trading day (pre-market). Using previous trade date: {previous_trade_day}")
            return previous_trade_day
        else:
            # 盘中或盘后
            print(f"Logic: Today is a trading day (market is open or has closed). Using today's date: {most_recent_trade_day}")
            return most_recent_trade_day

    except Exception as e:
        print(f"Warning: Could not fetch or parse trade calendar from API: {e}. Falling back to system date logic.")
        # Fallback to a safe option
        if now.hour < 9:
            return (now - timedelta(days=1)).strftime('%Y%m%d')
        else:
            return today_str

def get_backtest_data_v3(daily_df):
    """
    基于传入的日线数据DataFrame进行回测。这是一个纯计算函数。
    """
    try:
        if daily_df is None or daily_df.empty: 
            stats = {"win_rate": 0, "avg_premium": 0, "max_drawdown": 0, "count": 0, "avg_amplitude": 0, "profit_loss_ratio": 0}
            return [], stats, "最近一年无日线数据"
        
        limit_up_days = daily_df[daily_df['pct_chg'] > 9.8].copy()
        if limit_up_days.empty: 
            stats = {"win_rate": 0, "avg_premium": 0, "max_drawdown": 0, "count": 0, "avg_amplitude": 0, "profit_loss_ratio": 0}
            return [], stats, "最近一年内无涨停记录"
        
        results = []
        next_day_pcts = []
        next_day_amps = []
        
        # DataFrame已经排序，直接使用
        df_sorted = daily_df.sort_values(by='trade_date', ascending=True).reset_index(drop=True)
        limit_up_indices = df_sorted.index[df_sorted['pct_chg'] > 9.8]

        for idx in limit_up_indices:
            if idx + 1 < len(df_sorted):
                trade_date = df_sorted.loc[idx, 'trade_date']
                next_day_data = df_sorted.loc[idx + 1]
                
                next_day_chg = next_day_data['pct_chg']
                # 确保 pre_close 不为0，避免除零错误
                pre_close = next_day_data['pre_close']
                next_day_amp = ((next_day_data['high'] - next_day_data['low']) / pre_close * 100) if pre_close else 0

                next_day_pcts.append(next_day_chg)
                next_day_amps.append(next_day_amp)
                results.append({"date": trade_date, "actual_outcome": f"{next_day_chg:.2f}%", "amplitude": f"{next_day_amp:.2f}%"})

        if not next_day_pcts:
            stats = {"win_rate": 0, "avg_premium": 0, "max_drawdown": 0, "count": 0, "avg_amplitude": 0, "profit_loss_ratio": 0}
            return results, stats, "无有效的次日数据"

        next_day_pcts = np.array(next_day_pcts)
        
        cumulative_returns = np.cumprod(1 + next_day_pcts / 100)
        peak = np.maximum.accumulate(cumulative_returns)
        drawdown = (cumulative_returns - peak) / peak if peak.all() > 0 else np.array([0])
        max_drawdown = np.min(drawdown) * 100

        wins = next_day_pcts[next_day_pcts > 0]
        losses = next_day_pcts[next_day_pcts < 0]
        avg_win = np.mean(wins) if len(wins) > 0 else 0
        avg_loss = np.abs(np.mean(losses)) if len(losses) > 0 else 0
        profit_loss_ratio = avg_win / avg_loss if avg_loss > 0 else 0

        stats = {
            "count": len(next_day_pcts),
            "win_rate": np.mean(next_day_pcts > 0) * 100,
            "avg_premium": np.mean(next_day_pcts),
            "max_drawdown": max_drawdown,
            "avg_amplitude": np.mean(next_day_amps),
            "profit_loss_ratio": profit_loss_ratio
        }
        return results, stats, None
    except Exception as e:
        traceback.print_exc()
        stats = {"win_rate": 0, "avg_premium": 0, "max_drawdown": 0, "count": 0, "avg_amplitude": 0, "profit_loss_ratio": 0}
        return [], stats, str(e)

def test_api_endpoints():
    """独立的接口测试函数，用于在终端直接调试当前数据源的数据获取情况"""
    print(f"--- [开始] 数据源[{DATA_SOURCE}]接口连通性测试 ---")

    # 1. 检查数据源初始化
    # pro 对象在全局范围内初始化，这里直接使用
    print("\n[步骤1/4] 检查数据源初始化...")
    if pro is None:
        print("!!! 失败: 全局数据源对象 'pro' 未能初始化。")
        return
    else:
        print(f">>> 成功: 数据源 '{DATA_SOURCE}' 已初始化。")

    # 2. 测试 get_latest_trade_date()
    print("\n[步骤2/4] 测试交易日期计算...")
    trade_date = ""
    try:
        # 在测试模式下，强制重新计算日期，不依赖可能存在的缓存
        trade_date = get_latest_trade_date()
        print(f">>> 成功: 智能计算出的目标交易日为: {trade_date}")
    except Exception as e:
        print(f"!!! 失败: 计算交易日时发生错误。")
        traceback.print_exc()
        return

    # 3. 测试关键接口: limit_list_d (每日涨跌停个股)
    print(f"\n[步骤3/4] 测试'每日涨跌停个股'接口 (limit_list_d) for date: {trade_date} ...")
    try:
        # 在测试中直接调用，以便观察最原始的API返回和错误信息
        df, err = run_with_timeout(pro.limit_list_d, trade_date=trade_date, limit_type='U', fields=','.join(LIMIT_D_FIELDS))
        if err or df is None or df.empty:
            print(f'>>> 结果: 接口返回为空或出错: {err}。这很可能是导致前端显示"无符合条件标的"的直接原因。')
            print('>>> 请检查: 1. Tushare账号积分是否充足(需要5000分); 2. 当日市场是否确实无涨停股。')
        else:
            print(f">>> 成功: 获取到 {len(df)} 只涨停股票。")
            print("数据样例如下 (前5行):")
            print(df.head())
    except Exception as e:
        print(f"!!! 失败: 调用'每日涨跌停个股'接口时发生异常。")
        traceback.print_exc()

    # 4. 测试辅助接口: hm_list (游资名录)
    print("\n[步骤4/4] 测试'游资名录'接口 (hm_list)...")
    try:
        df, err = run_with_timeout(pro.hm_list)
        if err or df is None or df.empty:
            print(f">>> 结果: 接口返回为空或出错: {err}。")
            print(">>> 请检查: Tushare账号积分是否充足。")
        else:
            print(f">>> 成功: 获取到 {len(df)} 条游资记录。")
            print("数据样例如下 (前5行):")
            print(df.head())
    except Exception as e:
        print(f"!!! 失败: 调用'游资名录'接口时发生异常。")
        traceback.print_exc()

    print("\n--- [完成] 测试结束 ---")


# --- 定时任务与启动 ---
scheduler = BackgroundScheduler(daemon=True)
# 改为每6小时执行一次，以确保持续更新, 但现在由手动触发
# scheduler.add_job(fetch_and_calculate_data, 'interval', hours=6, misfire_grace_time=900)
scheduler.start()

@app.route('/api/add_stock', methods=['POST'])
def add_stock():
    data = request.get_json()
    ts_code = data.get('code')
    if not ts_code:
        return jsonify({"success": False, "error": "未提供股票代码"}), 400

    try:
        # 1. 为单个股票计算所有指标
        stock_pool_item, error = analyze_single_stock_for_pool(ts_code)
        if error:
            return jsonify({"success": False, "error": error}), 500
        
        # 2. 读取现有缓存
        cache_data = {'timestamp': '', 'trade_date': get_latest_trade_date(), 'data': []}
        if os.path.exists(CACHE_FILE):
            try:
                with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                    # 防止空文件错误
                    content = f.read()
                    if content:
                        cache_data = json.loads(content)
            except (json.JSONDecodeError, FileNotFoundError):
                pass # 如果文件有问题，使用默认空缓存

        # 3. 更新或插入数据
        # 标记为手动添加，以便前端可以做特殊样式（如果需要）
        stock_pool_item['manual'] = True
        
        found = False
        for i, stock in enumerate(cache_data['data']):
            if stock['code'] == ts_code:
                cache_data['data'][i] = stock_pool_item  # 存在则更新
                found = True
                break
        if not found:
            cache_data['data'].insert(0, stock_pool_item) # 不存在则添加到最前面

        # 4. 写回缓存
        cache_data['timestamp'] = datetime.now().isoformat()
        with open(CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(cache_data, f, ensure_ascii=False, indent=4)
        
        return jsonify({"success": True, "data": stock_pool_item})

    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": f"添加股票时发生内部错误: {e}"}), 500

def analyze_single_stock_for_pool(ts_code):
    """
    为指定的单个股票进行分析，并返回一个符合候选池格式的字典。
    此函数现在可以处理非涨停的股票。
    """
    try:
        trade_date = get_latest_trade_date()
        stock_info = {}

        # --- 数据获取 ---
        # 1. 基础信息 (代码, 名称, 行业)
        stock_basic_info = ALL_STOCKS_DF[ALL_STOCKS_DF['ts_code'] == ts_code]
        if stock_basic_info.empty:
            return None, f"无法在基础股票列表中找到 {ts_code}"
        stock_info.update(stock_basic_info.iloc[0].to_dict())

        # 2. 当日行情和指标
        single_day_df, _ = run_with_timeout(pro.daily, ts_code=ts_code, trade_date=trade_date)
        daily_basic_df, _ = run_with_timeout(pro.daily_basic, ts_code=ts_code, trade_date=trade_date)
        
        if single_day_df is None or single_day_df.empty:
            return None, f"无法获取 {ts_code} 在 {trade_date} 的日线数据"
        
        stock_info.update(single_day_df.iloc[0].to_dict())
        if daily_basic_df is not None and not daily_basic_df.empty:
            stock_info.update(daily_basic_df.iloc[0].to_dict())

        # 3. 如果是涨停股，获取更详细的涨停数据
        is_limit_up = stock_info.get('pct_chg', 0) > 9.8
        if is_limit_up:
            limit_up_df, _ = run_with_timeout(pro.limit_list_d, trade_date=trade_date, ts_code=ts_code, limit_type='U', fields=','.join(LIMIT_D_FIELDS))
            if limit_up_df is not None and not limit_up_df.empty:
                # 使用涨停数据覆盖，因为它更精确
                stock_info.update(limit_up_df.iloc[0].to_dict())
        
        # --- 数据补全 (兼容V6模型) ---
        daily_df = get_daily_data_with_cache(ts_code)
        limit_times = calculate_limit_times(daily_df, trade_date)
        stock_info.setdefault('limit_times', limit_times if is_limit_up else 0)
        stock_info.setdefault('fd_amount', 0)
        stock_info.setdefault('first_time', '15:00:00')
        stock_info.setdefault('open_times', 10 if not is_limit_up else stock_info.get('open_times', 0))
        stock_info.setdefault('float_mv', stock_info.get('circ_mv', stock_info.get('float_mv', 1)))

        # --- 模型计算 ---
        lhb_df, _ = run_with_timeout(pro.top_list, trade_date=trade_date, ts_code=ts_code)
        if lhb_df is None: lhb_df = pd.DataFrame()
        
        moneyflow_df, _ = run_with_timeout(pro.moneyflow, trade_date=trade_date, ts_code=ts_code)
        if moneyflow_df is None: moneyflow_df = pd.DataFrame()
        
        plate_strength_map = {} # 在此函数中，我们简化处理，不计算板块强度，或者可以传入
        
        prob, _ = calculate_probability_v6(stock_info, daily_df, lhb_df, moneyflow_df, plate_strength_map)
        
        # --- 构建reason字段 ---
        reason = stock_info.get('industry', '无题材描述')
        if stock_info.get('limit_times', 0) > 0:
            reason = f"{stock_info.get('limit_times', 0)}连板, {reason}"
        else:
            reason = f"日涨幅{stock_info.get('pct_chg', 0):.2f}%, {reason}"
            
        result = {
            'name': stock_info['name'],
            'code': ts_code,
            'probability': prob,
            'reason': reason
        }
        return result, None

    except Exception as e:
        traceback.print_exc()
        return None, f"分析股票 {ts_code} 时出错: {e}"


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1].lower() == 'test':
        test_api_endpoints()
    else:
        print("Starting ULTIMATE-FUSION Flask app (V12 - Background Jobs & PDF)...")
        # 不再在启动时阻塞式加载数据
        # fetch_and_calculate_data()
        app.run(host='0.0.0.0', port=8008, debug=False, use_reloader=False)
