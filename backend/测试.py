import tushare as ts
import pandas as pd
from datetime import datetime
import io

# --- 配置 ---
# 使用与 app.py 相同的 Token 初始化 Tushare
TUSHARE_TOKEN = '0156b4c980961ca69927ec69680e10479761e4978d702cab136cb929'
pd.set_option('display.max_rows', None) # 显示所有行
pd.set_option('display.width', 120) # 设置显示宽度，以更好地展示表格
pd.set_option('display.max_columns', None) # 显示所有列
pd.set_option('display.float_format', '{:.2f}'.format) # 浮点数格式化

# --- 初始化 ---
print("正在初始化Tushare Pro API...")
try:
    ts.set_token(TUSHARE_TOKEN)
    pro = ts.pro_api()
    print("Tushare Pro API 初始化成功。")
except Exception as e:
    print(f"Tushare Pro API 初始化失败: {e}")
    exit()

# --- 新增功能：加载游资知识库 ---
def load_famous_traders_kb():
    """从Tushare加载最新的游资名录并构建知识库"""
    print("正在加载游资名录知识库...")
    try:
        df = pro.hm_list(fields="org_code,org_name,name,desc,orgs")
        if df is None or df.empty:
            print("警告: 未能从Tushare获取游资名录，或列表为空。")
            return {}
        
        traders_kb = {}
        for _, row in df.iterrows():
            trader_name = row.get('name', '未知游资')
            # 确保orgs字段是字符串类型
            orgs_str = row.get('orgs')
            if orgs_str and isinstance(orgs_str, str):
                org_list = [org.strip() for org in orgs_str.split(',')]
                for org in org_list:
                    if org:
                        traders_kb[org] = trader_name
        print(f"游资知识库加载成功，共计 {len(traders_kb)} 个营业部席位。")
        return traders_kb
    except Exception as e:
        print(f"加载游资知识库时发生严重错误: {e}")
        return {}

# --- 新增功能：资金结构分析 ---
def analyze_capital_structure(ts_code, name, trade_date, top_inst_df, traders_kb):
    """对单个股票进行资金结构分析"""
    print("\n" + "="*60)
    print(f"  资金结构分析: {name} ({ts_code}) - {trade_date}")
    print("="*60)

    # 1. 资金流向分析
    try:
        mf_df = pro.moneyflow(ts_code=ts_code, trade_date=trade_date)
        if mf_df is not None and not mf_df.empty:
            print("\n[资金流向概览 (单位: 万元)]")
            flow_data = mf_df.iloc[0]
            net_mf_amount = flow_data['net_mf_amount']
            print(f"  净流入总额: {net_mf_amount:,.2f}")
            print(f"  小单净额: {flow_data['buy_sm_amount'] - flow_data['sell_sm_amount']:,.2f}")
            print(f"  中单净额: {flow_data['buy_md_amount'] - flow_data['sell_md_amount']:,.2f}")
            print(f"  大单净额: {flow_data['buy_lg_amount'] - flow_data['sell_lg_amount']:,.2f}")
            print(f"  特大单净额: {flow_data['buy_elg_amount'] - flow_data['sell_elg_amount']:,.2f}")
        else:
            print("\n[资金流向概览 (单位: 万元)]\n  - 无当日资金流向数据。")
    except Exception as e:
        print(f"\n[资金流向概览 (单位: 万元)]\n  - 查询资金流向数据时出错: {e}")

    # 2. 龙虎榜分析
    try:
        lhb_df = pro.top_list(ts_code=ts_code, trade_date=trade_date)
        if lhb_df is not None and not lhb_df.empty:
            print("\n[龙虎榜分析]")
            # 使用 io.StringIO 捕获 DataFrame 的 to_string 输出
            output = io.StringIO()
            lhb_df['famous_trader'] = lhb_df['exalter'].map(traders_kb).fillna(' - ')
            lhb_df_display = lhb_df[['exalter', 'buy', 'sell', 'famous_trader']]
            lhb_df_display.rename(columns={'exalter': '营业部', 'buy': '买入额(万)', 'sell': '卖出额(万)', 'famous_trader': '关联游资'}, inplace=True)
            
            # 分别获取买方和卖方数据
            buyers = lhb_df_display[lhb_df_display['买入额(万)'] > 0]
            sellers = lhb_df_display[lhb_df_display['卖出额(万)'] > 0]

            if not buyers.empty:
                print("\n买入席位:")
                print(buyers[['营业部', '买入额(万)', '关联游资']].to_string(index=False))
            
            if not sellers.empty:
                print("\n卖出席位:")
                print(sellers[['营业部', '卖出额(万)', '关联游资']].to_string(index=False))

            # 打印上榜理由
            reasons = lhb_df['reason'].unique()
            print(f"\n上榜理由: {', '.join(reasons)}")

        else:
            print("\n[龙虎榜分析]\n  - 该股今日未上龙虎榜。")
    except Exception as e:
        print(f"\n[龙虎榜分析]\n  - 查询龙虎榜数据时出错: {e}")
    
    # 3. 机构席位分析
    print("\n[机构席位分析]")
    stock_inst_df = top_inst_df[top_inst_df['ts_code'] == ts_code]
    if not stock_inst_df.empty:
        inst_data = stock_inst_df.iloc[0]
        print(f"  机构买入额: {inst_data['buy']:,.2f} 万元")
        print(f"  机构卖出额: {inst_data['sell']:,.2f} 万元")
        print(f"  机构净买入: {inst_data['net_buy']:,.2f} 万元")
    else:
        print("  - 今日无机构席位上榜。")
    
    print("="*60 + "\n")


# --- 主逻辑 ---
def main():
    # 加载游资知识库
    traders_kb = load_famous_traders_kb()

    # 获取用户输入的日期
    while True:
        input_date = input("请输入查询日期 (格式 YYYYMMDD)，或直接按 Enter 使用今天日期: ")
        if not input_date:
            target_date = datetime.now().strftime('%Y%m%d')
            print(f"未输入日期，将使用今天日期: {target_date}")
            break
        else:
            try:
                datetime.strptime(input_date, '%Y%m%d')
                target_date = input_date
                break
            except ValueError:
                print("日期格式错误，请输入有效的 YYYYMMDD 格式。")
    
    # 检查是否为交易日
    try:
        print(f"正在检查日期 {target_date} 是否为交易日...")
        trade_cal = pro.trade_cal(exchange='', start_date=target_date, end_date=target_date)
        if trade_cal.empty or trade_cal.iloc[0]['is_open'] == 0:
            print(f"{target_date} 不是交易日，程序退出。")
            return
        print(f"{target_date} 是交易日，开始获取数据...")
    except Exception as e:
        print(f"检查交易日历时出错: {e}")
        return

    # --- 预先获取全市场数据 ---
    try:
        print("正在预先获取当日全市场机构席位数据...")
        top_inst_df = pro.top_inst(trade_date=target_date)
        if top_inst_df is None: top_inst_df = pd.DataFrame()
        print("机构席位数据获取完成。")
    except Exception as e:
        print(f"获取机构席位数据时出错: {e}")
        top_inst_df = pd.DataFrame()

    # 定义要查询的数据类型
    limit_types = {
        'U': '涨停',
        'D': '跌停',
        'Z': '炸板'
    }

    # 循环获取并打印数据
    for limit_type, description in limit_types.items():
        print(f"\n--- 正在查询 {target_date} 的 {description} 数据 ---")
        try:
            # 确保请求所有需要的字段
            fields = 'trade_date,ts_code,name,close,pct_chg,fd_amount,float_mv,turnover_ratio,limit_times,open_times'
            df = pro.limit_list_d(trade_date=target_date, limit_type=limit_type, fields=fields)

            if df is not None and not df.empty:
                print(f"成功获取 {len(df)} 条 {description} 数据:")
                
                # 如果是涨停数据，则计算并添加'封单比'
                if limit_type == 'U':
                    # 替换0或NaN为一个极小值，防止除以0的错误
                    df['float_mv'] = df['float_mv'].replace(0, 1e-6)
                    df['封单比(%)'] = (df['fd_amount'] / df['float_mv']) * 100
                    # 重新排列列的顺序以获得更好的可读性
                    display_cols = ['ts_code', 'name', 'close', 'pct_chg', 'fd_amount', 'float_mv', '封单比(%)', 'turnover_ratio', 'limit_times', 'open_times']
                    print(df[display_cols].to_string(index=False))
                    
                    # 对所有涨停股票进行资金结构分析
                    print("\n--- 开始对所有涨停股票进行资金结构分析 ---")
                    for index, row in df.iterrows():
                        analyze_capital_structure(row['ts_code'], row['name'], target_date, top_inst_df, traders_kb)
                else:
                    print(df.to_string(index=False))
            else:
                print(f"该日无 {description} 数据。")
        except Exception as e:
            print(f"查询 {description} 数据时出错: {e}")

if __name__ == '__main__':
    main()
