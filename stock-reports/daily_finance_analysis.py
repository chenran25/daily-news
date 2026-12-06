# -*- coding: utf-8 -*-
"""
每日金融分析生成器 —— A股 + 美股，支持推送(_pushplus -> 微信/QQ)
真实数据源（公开、无需鉴权）：
  A股: 指数/ETF=腾讯 qt.gtimg.cn; 全A广度=新浪 getHQNodeData(hs_a); K线=新浪 getKLineData
 美股: 腾讯 qt.gtimg.cn (usXXX)
用法:
  python daily_finance_analysis.py --mode a          # 生成A股报告
  python daily_finance_analysis.py --mode us         # 生成美股报告
  python daily_finance_analysis.py --mode us --deliver   # 生成并推送微信
  python daily_finance_analysis.py --mode both       # 两份都生成
"""
import urllib.request, urllib.parse, json, re, ssl, time, math, os, sys, datetime, argparse, shutil
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
# 推送/邮件会带上 token 和授权码，这两处必须校验证书
VERIFY_CTX = ssl.create_default_context()

RED = "#e63946"; GREEN = "#2d6a4f"; GRAY = "#888"; BLUE = "#1a3a4a"

def http_get(url, n=5, gap=1.0, ref=None, timeout=15):
    last = None
    for _ in range(n):
        try:
            h = {"User-Agent": "Mozilla/5.0"}
            if ref: h["Referer"] = ref
            req = urllib.request.Request(url, headers=h)
            return urllib.request.urlopen(req, timeout=timeout, context=CTX).read()
        except Exception as e:
            last = e; time.sleep(gap)
    raise last

def tencent_quotes(symbols):
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    raw = http_get(url, ref="https://finance.qq.com").decode("gbk", "ignore")
    out = {}
    for line in raw.strip().split(";"):
        line = line.strip()
        if "=" not in line or '"' not in line: continue
        key = line.split("=")[0].replace("v_", "")
        p = line.split('"')[1].split("~")
        if len(p) <= 32: continue
        try:
            out[key] = {
                "name": p[1], "price": float(p[3]) if p[3] else 0.0,
                "pct": float(p[32]) if p[32] else 0.0,
                "ts": p[30] if len(p) > 30 else "",
            }
        except ValueError:
            continue
    return out

# ---------------- A股 ----------------
A_INDICES = [("sh000001","上证指数"),("sz399001","深证成指"),("sz399006","创业板指"),
             ("sh000688","科创50"),("sh000016","上证50"),("sh000300","沪深300"),
             ("sh000905","中证500"),("sh000852","中证1000"),("bj899050","北证50")]
A_ETFS = [("sh510300","沪深300"),("sh510500","中证500"),("sz159915","创业板"),("sh588000","科创50"),
          ("sh510050","上证50"),("sh512480","半导体"),("sh515220","煤炭"),("sh512800","银行"),
          ("sh512880","证券"),("sh512010","医药"),("sh515030","新能源车"),("sh512660","军工"),
          ("sh512200","房地产"),("sh515790","光伏"),("sz159995","芯片"),("sh515980","人工智能"),
          ("sz159755","电池"),("sz159865","养殖"),("sz159980","有色"),("sz159870","化工"),
          ("sz159996","家电"),("sh515170","食品饮料"),("sh512980","传媒"),("sz159998","计算机"),
          ("sh515880","通信"),("sh515210","钢铁"),("sh512580","环保"),("sh562510","旅游"),
          ("sz159745","建材"),("sh561560","电力"),("sh516780","稀土"),("sz159928","消费"),
          ("sh512690","酒"),("sh515050","5G通信"),("sh516160","新能源"),("sh515400","大数据"),
          ("sz159766","交运"),("sh516950","基建")]

def limit_threshold(code):
    if code.startswith("68") or code.startswith("30"): return 19.8
    if code.startswith("8") or code.startswith("4"): return 29.8
    return 9.8

def fetch_a_breadth():
    up=down=flat=limit_up=limit_down=0; total_amount=0.0; stocks=[]
    page=1
    while page<=80:
        url=("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1&node=hs_a"%page)
        try:
            arr=json.loads(http_get(url,ref="https://finance.sina.com.cn").decode("utf-8","ignore"))
        except Exception:
            break
        if not arr: break
        for s in arr:
            try:
                cp=float(s.get("changepercent") or 0); amt=float(s.get("amount") or 0); sym=s.get("symbol","")
            except (ValueError,TypeError): continue
            stocks.append({"name":s.get("name",""),"symbol":sym,"price":float(s.get("trade") or 0),"pct":cp,"amount":amt})
            total_amount+=amt
            if cp>0: up+=1
            elif cp<0: down+=1
            else: flat+=1
            th=limit_threshold(sym)
            if cp>=th: limit_up+=1
            elif cp<=-th: limit_down+=1
        if len(arr)<100: break
        page+=1; time.sleep(0.05)
    return {"up":up,"down":down,"flat":flat,"limit_up":limit_up,"limit_down":limit_down,
            "total_amount_yi":total_amount/1e8,"stocks":stocks}

def fetch_kline(symbol, days=60):
    url=("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d"%(symbol,days))
    arr=json.loads(http_get(url).decode("utf-8","ignore"))
    return [{"day":b["day"],"open":float(b["open"]),"high":float(b["high"]),
             "low":float(b["low"]),"close":float(b["close"])} for b in arr]

def ema(v,n):
    if not v: return []
    k=2/(n+1); out=[v[0]]
    for i in range(1,len(v)): out.append(v[i]*k+out[i-1]*(1-k))
    return out

def compute_indicators(bars):
    closes=[b["close"] for b in bars]; highs=[b["high"] for b in bars]; lows=[b["low"] for b in bars]
    L=len(closes)
    def ma(n): return sum(closes[-n:])/n if L>=n else sum(closes)/L
    ma5,ma20,ma60=ma(5),ma(20),ma(60)
    e12,e26=ema(closes,12),ema(closes,26)
    dif=[e12[i]-e26[i] for i in range(L)]
    dea=ema(dif,9)
    macd=[2*(dif[i]-dea[i]) for i in range(L)]
    K=D=50.0; ks=ds=js=[]
    for i in range(L):
        if i<8: rsv=50.0
        else:
            wh=max(highs[i-8:i+1]); wl=min(lows[i-8:i+1])
            rsv=(closes[i]-wl)/(wh-wl)*100 if wh!=wl else 50.0
        K=2/3*K+1/3*rsv; D=2/3*D+1/3*K; J=3*K-2*D
        ks.append(round(K,2)); ds.append(round(D,2)); js.append(round(J,2))
    mid=sum(closes[-20:])/20; var=sum((c-mid)**2 for c in closes[-20:])/20; std=math.sqrt(var)
    last=closes[-1]
    macd_cross=("金叉" if macd[-1]>0 and macd[-2]<=0 else "死叉" if macd[-1]<0 and macd[-2]>=0 else ("多头" if macd[-1]>0 else "空头"))
    above="站上" if last>ma20 else "跌破"
    kdj="超买" if ks[-1]>80 else "超卖" if ks[-1]<20 else "中性"
    verdict="偏多" if (last>ma20 and macd[-1]>0 and ks[-1]>ds[-1]) else "偏空" if (last<ma20 and macd[-1]<0) else "震荡"
    return {"ma5":round(ma5,2),"ma20":round(ma20,2),"ma60":round(ma60,2),
            "dif":round(dif[-1],2),"dea":round(dea[-1],2),"macd":round(macd[-1],2),
            "macd_hist":[round(x,2) for x in macd[-40:]],"macd_dif":[round(x,2) for x in dif[-40:]],
            "macd_dea":[round(x,2) for x in dea[-40:]],"k":ks[-1],"d":ds[-1],"j":js[-1],
            "mid":round(mid,2),"upper":round(mid+2*std,2),"lower":round(mid-2*std,2),
            "last":round(last,2),"above_ma20":above,"macd_cross":macd_cross,"kdj_state":kdj,"verdict":verdict,
            "candle":[[b["day"][5:],b["open"],b["close"],b["low"],b["high"]] for b in bars[-40:]]}

def fetch_us_kline(symbol, days=60):
    """新浪美股日K（US_MinKService），返回最近 days 根 bars（与 compute_indicators 兼容）。"""
    url=("https://stock.finance.sina.com.cn/usstock/api/json_v2.php/"
         "US_MinKService.getDailyK?symbol=%s"%symbol)
    arr=json.loads(http_get(url,ref="https://finance.sina.com.cn").decode("utf-8","ignore"))
    bars=[{"day":b["d"],"open":float(b["o"]),"high":float(b["h"]),
           "low":float(b["l"]),"close":float(b["c"])} for b in arr]
    return bars[-days:]

# ---------------- 美股 ----------------
US_INDEX=[("usDJI","道琼斯"),("usIXIC","纳斯达克"),("usSPY","标普500(ETF)"),("usVIX","VIX恐慌")]
US_TECH=[("usAAPL","苹果"),("usMSFT","微软"),("usNVDA","英伟达"),("usTSLA","特斯拉"),
         ("usAMZN","亚马逊"),("usGOOGL","谷歌"),("usMETA","Meta")]
US_CN=[("usBABA","阿里巴巴"),("usJD","京东"),("usPDD","拼多多"),("usNIO","蔚来"),
        ("usBIDU","百度"),("usBILI","哔哩哔哩")]
US_ETF=[("usQQQ","纳指100ETF"),("usSOXX","半导体ETF"),("usTLT","长债ETF"),
        ("usGLD","黄金ETF"),("usXLE","能源ETF"),("usXLF","金融ETF")]

def fetch_us_universe():
    syms={}
    for lst in (US_INDEX,US_TECH,US_CN,US_ETF):
        for s,_ in lst: syms[s]=_
    raw=tencent_quotes(list(syms.keys()))
    # 归类
    def grab(lst):
        return [{"sym":s,"name":n,"price":raw.get(s,{}).get("price",0.0),"pct":raw.get(s,{}).get("pct",0.0)} for s,n in lst if s in raw]
    idx=grab(US_INDEX); tech=grab(US_TECH); cn=grab(US_CN); etf=grab(US_ETF)
    # 报告日期：取行情时间戳里的美东交易日（如 "2026-10-28 16:00:01"），
    # 北京时间早上跑时它是前一天，用北京"今天"会把日期标错一天。
    stamps=[v["ts"][:10] for v in raw.values() if len(v.get("ts",""))>=10 and v["ts"][4]=="-"]
    trade_date=max(stamps) if stamps else datetime.date.today().strftime("%Y-%m-%d")
    return {"index":idx,"tech":tech,"cn":cn,"etf":etf,"trade_date":trade_date}

# ---------------- HTML 通用 ----------------
def pct_color(v): return RED if v>0 else (GREEN if v<0 else GRAY)

def html_shell(title, head_sub, headline, sections_html):
    return f'''<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<script src="https://registry.npmmirror.com/echarts/5.4.3/files/dist/echarts.min.js"></script>
<script>window.echarts||document.write('<script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"><\\/script>');</script>
<style>
*{{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
body{{background:#f4f6fa;color:#1a3a4a;padding:24px}}
.wrap{{max-width:1100px;margin:0 auto}}
header{{background:linear-gradient(135deg,#1a3a4a,#2d6a4f);color:#fff;border-radius:16px;padding:22px 26px;margin-bottom:18px}}
header h1{{font-size:22px;font-weight:700}} header .sub{{opacity:.85;margin-top:6px;font-size:14px}}
.headline{{margin-top:12px;font-size:16px;font-weight:600;color:#ffd166}}
section{{background:#fff;border-radius:14px;padding:18px 20px;margin-bottom:16px;box-shadow:0 2px 10px rgba(0,0,0,.04)}}
h2{{font-size:17px;margin-bottom:14px;border-left:4px solid #7EC8E3;padding-left:10px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:12px}}
.card{{background:#f7fafc;border-radius:10px;padding:12px;text-align:center}}
.cname{{font-size:13px;color:#555}} .cval{{font-size:20px;font-weight:700;margin:4px 0}} .cpct{{font-size:14px;font-weight:600}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;text-align:center}}
.kpi{{background:#f7fafc;border-radius:10px;padding:14px}} .kpi .n{{font-size:24px;font-weight:800}} .kpi .l{{font-size:13px;color:#666;margin-top:4px}}
.row2{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{padding:7px 8px;text-align:left;border-bottom:1px solid #eef1f5}}
th{{color:#666;font-weight:600;background:#fafbfc}}
.note{{font-size:12px;color:#888;margin-top:8px}}
.tip{{font-size:11px;color:#999;margin-top:6px;line-height:1.5}}
.explain{{font-size:12px;color:#5b6b75;background:#f3f8fb;border-radius:8px;padding:8px 12px;margin-top:10px;line-height:1.8}}
.risk{{background:#fff4f4;border:1px solid #f3c2c2;color:#a33;border-radius:12px;padding:14px 18px;font-size:13px;margin-top:8px}}
ul{{line-height:1.9;font-size:14px;padding-left:18px}}
@media(max-width:680px){{body{{padding:12px}}.kpis{{grid-template-columns:repeat(2,1fr)}}.row2{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">
<header><h1>{title}</h1><div class="sub">{head_sub}</div><div class="headline">📌 {headline}</div></header>
{sections_html}
<div class="risk">⚠️ 风险提示：以上分析基于公开行情数据自动生成，仅供研究参考，<b>不构成任何投资建议</b>。市场有风险，决策需独立判断并自担风险。</div>
</div>__ECHARTS__</body></html>'''

def cards_html(items):
    h=""
    for it in items:
        c=pct_color(it["pct"])
        h+=f'<div class="card"><div class="cname">{it["name"]}</div><div class="cval" style="color:{c}">{it["price"]:.2f}</div><div class="cpct" style="color:{c}">{it["pct"]:+.2f}%</div></div>'
    return h

def bars_js(div_id, data, color):
    # data: list of [name,pct]
    return f'''echarts.init(document.getElementById('{div_id}')).setOption({{
      grid:{{left:80,right:30,top:20,bottom:20}},
      tooltip:{{trigger:'axis',axisPointer:{{type:'shadow'}},formatter:'{{b}}: {{c}}%'}},
      xAxis:{{type:'value',axisLabel:{{formatter:'{{value}}%'}}}},
      yAxis:{{type:'category',data:{json.dumps([d[0] for d in data])}.reverse()}},
      series:[{{type:'bar',data:{json.dumps([d[1] for d in data])}.reverse(),itemStyle:{{color:'{color}'}},
        label:{{show:true,position:'right',formatter:'{{c}}%'}}}}]}});'''

# ---------------- 名词解释（写给不熟悉术语的读者） ----------------
def tip(t): return f'<div class="tip">{t}</div>'
def explain(t): return f'<div class="explain">📖 {t}</div>'

T_MA20="过去20个交易日的平均价，现价在它上面算偏强、下面算偏弱"
T_MACD="看涨跌的力量：多头=上涨占上风，空头=下跌占上风；金叉/死叉=刚由弱转强/刚由强转弱"
T_KDJ="看短期是否涨跌过头：超买=涨多了容易回调，超卖=跌多了容易反弹，中性=不偏不倚"
T_STAND="现价在20日均线上方（站上）还是下方（跌破）"
T_TECH=("<b>布林带(BOLL)</b>：价格大多在上轨和下轨之间波动，靠近上轨偏热、靠近下轨偏冷，中轨就是20日均线。"
        "<b>偏多/偏空/震荡</b>：把均线、MACD、KDJ 放在一起得出的方向判断，只代表技术面，不是买卖建议。")

def table_html(rows):
    h="<table><tr><th>名称</th><th>代码</th><th>涨跌幅</th><th>现价</th></tr>"
    for r in rows:
        c=pct_color(r["pct"]); sym=r.get("sym") or r.get("symbol","")
        h+=f'<tr><td>{r["name"]}</td><td>{sym}</td><td style="color:{c}">{r["pct"]:+.2f}%</td><td>{r["price"]:.2f}</td></tr>'
    return h+"</table>"

# ---------------- A股报告 ----------------
def build_a_report():
    print("  [A] 指数...")
    idx=tencent_quotes([s for s,_ in A_INDICES])
    idx_items=[{"name":n,"price":idx.get(s,{}).get("price",0.0),"pct":idx.get(s,{}).get("pct",0.0)} for s,n in A_INDICES if s in idx]
    print("  [A] 广度(全A分页)...")
    br=fetch_a_breadth()
    print("  [A] ETF...")
    etf_raw=tencent_quotes([s for s,_ in A_ETFS])
    etfs=[{"name":n,"price":etf_raw.get(s,{}).get("price",0.0),"pct":etf_raw.get(s,{}).get("pct",0.0)} for s,n in A_ETFS if s in etf_raw]
    etfs_sorted=sorted(etfs,key=lambda x:x["pct"],reverse=True)
    print("  [A] K线/技术指标...")
    ksh=fetch_kline("sh000001",60); kcyb=fetch_kline("sz399006",60)
    ind_sh=compute_indicators(ksh); ind_cyb=compute_indicators(kcyb)
    trade_date=ksh[-1]["day"]
    # 情绪：三项各自 0-100 再加权，极端行情也不会直接触底
    cyb=idx.get("sz399006",{}).get("pct",0)
    ud=br["up"]+br["down"]; breadth_s=br["up"]/ud*100 if ud else 50          # 上涨家数占比
    lim=br["limit_up"]+br["limit_down"]; limit_s=br["limit_up"]/lim*100 if lim else 50  # 涨停占涨跌停比
    cyb_s=max(0,min(100,50+cyb*10))                                           # 创业板：平盘 50，每 1% ±10
    score=round(0.6*breadth_s+0.2*limit_s+0.2*cyb_s,1)
    band="情绪高涨" if score>=70 else "偏暖" if score>=55 else "中性" if score>=45 else "偏冷" if score>=30 else "情绪冰点"
    sh_pct=idx.get("sh000001",{}).get("pct",0)
    headline=(f"指数全线调整，成长/科创领跌（创业板 {cyb:+.2f}%），{band}" if sh_pct<0 and cyb<sh_pct
              else f"指数红盘，市场{band}，赚钱效应回升" if sh_pct>0 else f"指数分化震荡，市场{band}")
    stocks=br["stocks"]
    gainers=sorted([s for s in stocks if s["pct"]>=9.8],key=lambda x:x["pct"],reverse=True)[:12]
    losers=sorted([s for s in stocks if s["pct"]<=-9.8],key=lambda x:x["pct"])[:12]
    top_amt=sorted(stocks,key=lambda x:x["amount"],reverse=True)[:12]
    echarts=f'''<script>
    var RED="{RED}",GREEN="{GREEN}";
    echarts.init(document.getElementById('pie')).setOption({{tooltip:{{trigger:'item',formatter:'{{b}}: {{c}}家 ({{d}}%)'}},legend:{{bottom:0}},
      series:[{{type:'pie',radius:['40%','65%'],center:['50%','45%'],
        data:[{{name:'上涨',value:{br['up']},itemStyle:{{color:RED}}}},{{name:'下跌',value:{br['down']},itemStyle:{{color:GREEN}}}},{{name:'平盘',value:{br['flat']},itemStyle:{{color:'#cfd8dc'}}}}],
        label:{{formatter:'{{b}}\\n{{c}}'}}}}]}});
    echarts.init(document.getElementById('gauge')).setOption({{series:[{{type:'gauge',min:0,max:100,center:['50%','55%'],
      axisLine:{{lineStyle:{{width:14,color:[[0.3,'#2d6a4f'],[0.55,'#e9c46a'],[1,'#e63946']]}}}},
      detail:{{formatter:'{{value}}',fontSize:26}},data:[{{value:{score},name:'情绪'}}]}}]}});
    {bars_js('etfUp',[[e['name'],e['pct']] for e in etfs_sorted[:8]],RED)}
    {bars_js('etfDn',[[e['name'],e['pct']] for e in etfs_sorted[-8:][::-1]],GREEN)}
    (function(){{var cd={json.dumps(ind_sh['candle'])};var dates=cd.map(d=>d[0]);var ohlc=cd.map(d=>[d[1],d[2],d[3],d[4]]);
      echarts.init(document.getElementById('kline')).setOption({{grid:{{left:55,right:20,top:20,bottom:30}},tooltip:{{trigger:'axis'}},
        xAxis:{{type:'category',data:dates}},yAxis:{{scale:true}},
        series:[{{type:'candlestick',data:ohlc,itemStyle:{{color:RED,color0:GREEN,borderColor:RED,borderColor0:GREEN}}}}]}});}})();
    </script>'''
    secs=f'''
    <section><h2>一、指数全景</h2><div class="grid">{cards_html(idx_items)}</div>
      <div class="note">口径：腾讯财经实时行情，涨红跌绿（A股惯例）。</div>
      {explain("<b>上证指数</b>：上海交易所全部股票，大盘股为主；<b>深证成指</b>：深圳交易所的代表性公司；"
               "<b>创业板指/科创50</b>：成长型、科技型公司，波动比大盘大；<b>上证50/沪深300</b>：最大的50/300家公司，代表大盘蓝筹；"
               "<b>中证500/中证1000</b>：中小盘公司；<b>北证50</b>：北京交易所的创新型中小企业。")}</section>
    <section><h2>二、市场广度</h2><div class="kpis">
      <div class="kpi"><div class="n" style="color:{RED}">{br['up']}</div><div class="l">上涨家数</div></div>
      <div class="kpi"><div class="n" style="color:{GREEN}">{br['down']}</div><div class="l">下跌家数</div></div>
      <div class="kpi"><div class="n" style="color:{RED}">{br['limit_up']}</div><div class="l">涨停(约)</div>{tip("涨到当天上限，不能再涨")}</div>
      <div class="kpi"><div class="n" style="color:{GREEN}">{br['limit_down']}</div><div class="l">跌停(约)</div>{tip("跌到当天下限，不能再跌")}</div></div>
      <div class="row2" style="margin-top:14px"><div><div id="pie" style="height:240px"></div></div><div><div id="gauge" style="height:240px"></div></div></div>
      <div class="note">两市合计成交额约 <b>{br['total_amount_yi']:.0f} 亿元</b>。涨跌停按各板块阈值近似统计（主板≈10%、双创≈20%、北交≈30%）。</div>
      {explain("<b>市场广度</b>：全部A股里涨的和跌的各有多少家。指数可能被几只大公司拉动，广度更能看出大多数股票的真实冷暖。"
               "<b>成交额</b>：当天所有股票买卖的总金额，越大说明交易越活跃（俗称放量）。")}</section>
    <section><h2>三、情绪温度计</h2><div class="kpis">
      <div class="kpi"><div class="n" style="color:{BLUE}">{score}</div><div class="l">情绪得分(0-100)</div>{tip("越高市场越热，50 左右是中性")}</div>
      <div class="kpi"><div class="n" style="color:#7EC8E3">{band}</div><div class="l">情绪状态</div>{tip("冰点→偏冷→中性→偏暖→高涨")}</div></div>
      <div class="note">算法：上涨家数占比×60% + 涨停占涨跌停比×20% + 创业板得分（平盘50分，每涨跌1%加减10分）×20%。
        今日三项分别为 {breadth_s:.0f} / {limit_s:.0f} / {cyb_s:.0f}。启发式打分，非精准预测。</div></section>
    <section><h2>四、板块/赛道轮动（行业ETF涨跌幅 proxy）</h2><div class="row2">
      <div><div id="etfUp" style="height:280px"></div></div><div><div id="etfDn" style="height:280px"></div></div></div>
      <div class="note">以主要行业/赛道 ETF 当日涨跌幅刻画板块强弱。北向资金因公开源2024-08起净买额停更，本报告暂不列。</div>
      {explain("<b>ETF</b>：把一篮子股票打包成一只基金，像股票一样买卖。某个行业 ETF 涨跌多少，基本就是这个行业当天的冷热；"
               "<b>板块轮动</b>：资金在不同行业之间来回切换，今天炒这个、明天炒那个。")}</section>
    <section><h2>五、技术指标（上证指数）</h2><div id="kline" style="height:320px"></div>
      <div class="kpis" style="margin-top:12px">
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_sh['ma20']}</div><div class="l">MA20</div>{tip(T_MA20)}</div>
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_sh['macd_cross']}</div><div class="l">MACD(12,26,9)</div>{tip(T_MACD)}</div>
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_sh['kdj_state']}</div><div class="l">KDJ(9,3,3)</div>{tip(T_KDJ)}</div>
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_sh['above_ma20']}MA20</div><div class="l">均线站位</div>{tip(T_STAND)}</div></div>
      <div class="note">上证结论：<b>{ind_sh['verdict']}</b>；创业板：<b>{ind_cyb['verdict']}</b>。BOLL中轨{ind_sh['mid']}/上轨{ind_sh['upper']}/下轨{ind_sh['lower']}。</div>
      {explain("<b>K线图</b>：每根柱子是一天，红色=当天收盘比开盘高（涨），绿色=收盘比开盘低（跌），上下的细线是当天最高/最低价。" + T_TECH)}</section>
    <section><h2>六、强势 / 弱势 / 成交额 TOP</h2><div class="row2">
      <div><h3 style="font-size:14px;margin-bottom:8px;color:{RED}">涨停/强势股 TOP（≥9.8%）</h3>{table_html(gainers)}</div>
      <div><h3 style="font-size:14px;margin-bottom:8px;color:{GREEN}">跌停/弱势股 TOP（≤-9.8%）</h3>{table_html(losers)}</div></div>
      <div style="margin-top:14px"><h3 style="font-size:14px;margin-bottom:8px">成交额 TOP（亿元）</h3>
        <table><tr><th>名称</th><th>代码</th><th>成交额</th><th>涨幅</th></tr>
        {''.join(f'<tr><td>{s["name"]}</td><td>{s["symbol"]}</td><td>{s["amount"]/1e8:.1f}</td><td style="color:{pct_color(s["pct"])}">{s["pct"]:+.2f}%</td></tr>' for s in top_amt)}</table></div></section>
    <section><h2>七、次日关注</h2><ul>
      <li>量能：今日成交约 {br['total_amount_yi']:.0f} 亿，关注次日能否放量确认方向。</li>
      <li>关键点位：上证 MA20（{ind_sh['ma20']}）为多空分水岭，{ind_sh['above_ma20']}需观察回踩确认。</li>
      <li>主线确认：观察今日领涨赛道次日是否延续，避免一日游。</li>
      <li>风险信号：涨停骤减/跌停扩大/创业板破位，需降低风险暴露。</li></ul></section>'''
    html=html_shell(f"每日金融分析 · A股 {trade_date}", f"{trade_date}（交易日）· 数据源：腾讯/新浪公开行情",
                    headline, secs).replace("__ECHARTS__",echarts)
    return trade_date, html, (f"📊 每日金融分析·A股 {trade_date}\n"
        f"【指数】上证{idx.get('sh000001',{}).get('pct',0):+.2f}% 深成指{idx.get('sz399001',{}).get('pct',0):+.2f}% 创业板{cyb:+.2f}%\n"
        f"【广度】涨{br['up']}/跌{br['down']} 涨停{br['limit_up']} 跌停{br['limit_down']} 成交{br['total_amount_yi']:.0f}亿\n"
        f"【情绪】{score} {band}｜【技术】上证{ind_sh['verdict']}(MACD{ind_sh['macd_cross']})\n"
        f"【定性】{headline}\n"
        f"【名词】广度=涨/跌家数；情绪0-100越高越热；MACD多头/空头=上涨/下跌力量占上风\n"
        f"⚠️基于公开数据，不构成投资建议")

# ---------------- 美股报告 ----------------
def us_open_bj():
    """今晚美股开盘的北京时间：夏令时 21:30，冬令时 22:30。"""
    try:
        from zoneinfo import ZoneInfo
        bj=ZoneInfo("Asia/Shanghai"); d=datetime.datetime.now(bj).date()
        ny_open=datetime.datetime(d.year,d.month,d.day,9,30,tzinfo=ZoneInfo("America/New_York"))
        return ny_open.astimezone(bj).strftime("%H:%M")
    except Exception:
        return "21:30（冬令时 22:30）"

def build_us_report():
    print("  [US] 抓取宇宙...")
    u=fetch_us_universe()
    td=u["trade_date"]
    idx=u["index"]; tech=u["tech"]; cn=u["cn"]; etf=u["etf"]
    allu=tech+cn+etf
    up=sum(1 for x in allu if x["pct"]>0); down=sum(1 for x in allu if x["pct"]<0)
    # VIX
    vix=None
    for x in idx:
        if "VIX" in x["name"]: vix=x["pct"],x["price"]
    vixv=next((x["price"] for x in idx if "VIX" in x["name"]),0.0)
    vix_txt=("恐慌偏高" if vixv>30 else "恐慌温和" if vixv>20 else "恐慌低位")
    dix=next((x for x in idx if "道琼" in x["name"]),{"pct":0}); nix=next((x for x in idx if "纳斯" in x["name"]),{"pct":0})
    spy=next((x for x in idx if "标普" in x["name"]),{"pct":0})
    if dix["pct"]<0 and nix["pct"]<0: headline=f"美股三大指数集体走弱，纳指 {nix['pct']:+.2f}%，VIX {vixv:.1f}（{vix_txt}）"
    elif dix["pct"]>0 and nix["pct"]>0: headline=f"美股风险偏好回升，道指 {dix['pct']:+.2f}%、纳指 {nix['pct']:+.2f}%"
    else: headline=f"美股分化震荡，道指 {dix['pct']:+.2f}%、纳指 {nix['pct']:+.2f}%，VIX {vixv:.1f}"
    tech_s=sorted(tech,key=lambda x:x["pct"],reverse=True)
    cn_s=sorted(cn,key=lambda x:x["pct"],reverse=True)
    etf_s=sorted(etf,key=lambda x:x["pct"],reverse=True)
    # 技术指标：纳斯达克100(QQQ) / 标普500(SPY) 日K
    print("  [US] K线/技术指标...")
    kqqq=fetch_us_kline("QQQ",60); kspy=fetch_us_kline("SPY",60)
    ind_qqq=compute_indicators(kqqq); ind_spy=compute_indicators(kspy)
    echarts=f'''<script>
    var RED="{RED}",GREEN="{GREEN}";
    {bars_js('techBar',[[e['name'],e['pct']] for e in tech_s],RED if tech_s[0]['pct']>=0 else GREEN)}
    {bars_js('cnBar',[[e['name'],e['pct']] for e in cn_s],RED if cn_s[0]['pct']>=0 else GREEN)}
    {bars_js('etfBar',[[e['name'],e['pct']] for e in etf_s],RED if etf_s[0]['pct']>=0 else GREEN)}
    echarts.init(document.getElementById('vixg')).setOption({{series:[{{type:'gauge',min:0,max:50,center:['50%','55%'],
      axisLine:{{lineStyle:{{width:14,color:[[0.4,'#2d6a4f'],[0.6,'#e9c46a'],[1,'#e63946']]}}}},
      detail:{{formatter:'{{value}}',fontSize:26}},data:[{{value:{vixv},name:'VIX'}}]}}]}});
    (function(){{var cd={json.dumps(ind_qqq['candle'])};var dates=cd.map(d=>d[0]);var ohlc=cd.map(d=>[d[1],d[2],d[3],d[4]]);
      echarts.init(document.getElementById('usKline')).setOption({{grid:{{left:55,right:20,top:20,bottom:30}},tooltip:{{trigger:'axis'}},
        xAxis:{{type:'category',data:dates}},yAxis:{{scale:true}},
        series:[{{type:'candlestick',data:ohlc,itemStyle:{{color:RED,color0:GREEN,borderColor:RED,borderColor0:GREEN}}}}]}});}})();
    </script>'''
    secs=f'''
    <section><h2>一、美股指数全景</h2><div class="grid">{cards_html(idx)}</div>
      <div class="note">口径：腾讯财经美股实时行情，涨红跌绿。</div>
      {explain("<b>道琼斯</b>：30家美国老牌大公司；<b>纳斯达克</b>：以科技公司为主，波动比较大；"
               "<b>标普500</b>：美国最大的500家公司，最能代表美股整体（这里用跟踪它的 SPY 基金代替）；"
               "<b>VIX</b>：恐慌指数，见下面「市场解读」。")}</section>
    <section><h2>二、大型科技股</h2><div class="row2">
      <div><div id="techBar" style="height:300px"></div></div>
      <div>{table_html(tech_s)}</div></div>
      {explain("苹果、微软、英伟达、特斯拉、亚马逊、谷歌、Meta 这几家市值最大的科技公司，在指数里占比很高，它们的涨跌很大程度决定了纳指和标普的方向。")}</section>
    <section><h2>三、中概股</h2><div class="row2">
      <div><div id="cnBar" style="height:260px"></div></div>
      <div>{table_html(cn_s)}</div></div>
      {explain("<b>中概股</b>：在美国上市的中国公司股票。它们同时受美股行情和国内政策、经济消息影响，常被用来观察海外资金对中国资产的态度。")}</section>
    <section><h2>四、板块 / 资产 ETF 强弱</h2><div class="row2">
      <div><div id="etfBar" style="height:260px"></div></div>
      <div>{table_html(etf_s)}</div></div>
      <div class="note">以主要行业/资产 ETF 涨跌幅刻画风险偏好与板块强弱（QQQ纳指100/SOXX半导体/TLT长债/GLD黄金/XLE能源/XLF金融）。</div>
      {explain("<b>ETF</b>：把一篮子股票或资产打包成一只基金，像股票一样买卖，看它就知道这一类资产的冷热。"
               "<b>TLT 长债、GLD 黄金</b>是避险资产，它们涨而股票跌，通常说明资金在躲风险；"
               "<b>风险偏好</b>：投资者愿意冒险的程度，科技股、半导体领涨一般代表风险偏好高。")}</section>
    <section><h2>五、技术指标（纳斯达克100 QQQ / 标普500 SPY）</h2><div id="usKline" style="height:320px"></div>
      <div class="kpis" style="margin-top:12px">
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_qqq['ma20']}</div><div class="l">QQQ MA20</div>{tip(T_MA20)}</div>
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_qqq['macd_cross']}</div><div class="l">MACD(12,26,9)</div>{tip(T_MACD)}</div>
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_qqq['kdj_state']}</div><div class="l">KDJ(9,3,3)</div>{tip(T_KDJ)}</div>
        <div class="kpi"><div class="n" style="color:{BLUE}">{ind_qqq['above_ma20']}MA20</div><div class="l">均线站位</div>{tip(T_STAND)}</div></div>
      <div class="note">QQQ结论：<b>{ind_qqq['verdict']}</b>；SPY：<b>{ind_spy['verdict']}</b>。BOLL中轨{ind_qqq['mid']}/上轨{ind_qqq['upper']}/下轨{ind_qqq['lower']}。口径：新浪美股日K（最近60交易日），纳斯达克100 ETF 作成长股代表、标普500 ETF 作宽基代表。</div>
      {explain("<b>K线图</b>：每根柱子是一天，红色=当天收盘比开盘高（涨），绿色=收盘比开盘低（跌），上下的细线是当天最高/最低价。"
               "<b>QQQ</b>：跟踪纳斯达克100（最大的100家非金融公司，科技股为主）的基金；<b>SPY</b>：跟踪标普500的基金。" + T_TECH)}</section>
    <section><h2>六、市场解读</h2><div class="kpis">
      <div class="kpi"><div class="n" style="color:{BLUE}">{vixv:.1f}</div><div class="l">VIX 恐慌指数</div>{tip("市场预期未来一个月波动有多大：20以下平静，20–30有点紧张，30以上明显恐慌")}</div>
      <div class="kpi"><div class="n" style="color:#7EC8E3">{vix_txt}</div><div class="l">情绪定性</div>{tip("按 VIX 数值给出的情绪判断")}</div>
      <div class="kpi"><div class="n" style="color:{RED}">{up}</div><div class="l">样本上涨</div>{tip("本报告跟踪的19只股票/基金里今天上涨的数量")}</div>
      <div class="kpi"><div class="n" style="color:{GREEN}">{down}</div><div class="l">样本下跌</div>{tip("同上，今天下跌的数量")}</div></div>
      <div id="vixg" style="height:240px;margin-top:12px"></div>
      <div class="note">样本覆盖 7 只大型科技 + 6 只中概 + 6 只资产 ETF，用于观察广度。</div></section>
    <section><h2>七、关注要点</h2><ul>
      <li>VIX 处于 <b>{vix_txt}</b>（{vixv:.1f}），关注波动是否放大。</li>
      <li>科技股与中概股当日强弱分化情况（见上表），判断风险偏好。</li>
      <li>北京时间今晚 {us_open_bj()} 美股开盘，关注盘前期货与重磅数据。</li>
      <li>若纳指/中概持续破位、VIX 走高，需警惕回调扩散。</li></ul></section>'''
    html=html_shell(f"每日金融分析 · 美股 {td}", f"{td}（美股上一交易日/盘前）· 数据源：腾讯财经美股行情",
                    headline, secs).replace("__ECHARTS__",echarts)
    return td, html, (f"📊 每日金融分析·美股 {td}\n"
        f"【指数】道指{dix['pct']:+.2f}% 纳指{nix['pct']:+.2f}% 标普500ETF{spy['pct']:+.2f}% VIX{vixv:.1f}\n"
        f"【大型科技】"+ " ".join(f"{x['name']}{x['pct']:+.2f}%" for x in tech_s[:5])+f"\n"
        f"【中概】"+ " ".join(f"{x['name']}{x['pct']:+.2f}%" for x in cn_s)+f"\n"
        f"【技术】纳指100(QQQ){ind_qqq['verdict']}(MACD{ind_qqq['macd_cross']}) 标普500(SPY){ind_spy['verdict']}\n"
        f"【定性】{headline}\n"
        f"【名词】VIX=恐慌指数(20以下平静/30以上恐慌)；中概=美国上市的中国公司；MACD多头/空头=上涨/下跌力量占上风\n"
        f"⚠️基于公开数据，不构成投资建议")

# ---------------- 推送 ----------------
def deliver(title, md):
    cfg=load_cfg()
    token=cfg.get("pushplus_token","")
    if not token:
        print("  [推送] 未配置 pushplus_token，跳过微信推送（报告已存本地）。")
        return False
    channel=cfg.get("pushplus_channel","wechat")
    # markdown 里单个换行会被并成一段，摘要每行之间空一行
    content="\n\n".join(l for l in md.split("\n") if l.strip())
    body=json.dumps({"token":token,"title":title,"content":content,"template":"markdown","channel":channel})
    try:
        req=urllib.request.Request("https://www.pushplus.plus/send",data=body.encode("utf-8"),
            headers={"Content-Type":"application/json"},method="POST")
        resp=json.loads(urllib.request.urlopen(req,timeout=15,context=VERIFY_CTX).read().decode("utf-8","ignore"))
        print("  [推送]", resp.get("msg") or resp)
        return resp.get("code")==200
    except Exception as e:
        print("  [推送] 失败:",e); return False

def send_serverchan(title, md):
    """Server酱推送到微信：Turbo 版 SendKey 以 SCT 开头，Server酱³ 以 sctp 开头。"""
    key=load_cfg().get("serverchan_sendkey","").strip()
    if not key:
        print("  [Server酱] 未配置 serverchan_sendkey，跳过。"); return False
    m=re.match(r"sctp(\d+)t",key)
    url=f"https://{m.group(1)}.push.ft07.com/send/{key}.send" if m else f"https://sctapi.ftqq.com/{key}.send"
    content="\n\n".join(l for l in md.split("\n") if l.strip())
    body=urllib.parse.urlencode({"title":title,"desp":content}).encode("utf-8")
    try:
        req=urllib.request.Request(url,data=body,headers={"Content-Type":"application/x-www-form-urlencoded"},method="POST")
        resp=json.loads(urllib.request.urlopen(req,timeout=15,context=VERIFY_CTX).read().decode("utf-8","ignore"))
        print("  [Server酱]", resp.get("message") or resp)
        return resp.get("code")==0
    except Exception as e:
        print("  [Server酱] 失败:",e); return False

def load_cfg():
    cfg={}
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),"config.json"),encoding="utf-8") as f:
            cfg=json.load(f) or {}
    except Exception:
        cfg={}
    env_map={
        "serverchan_sendkey":("SERVER_CHAN_KEY","SERVERCHAN_SENDKEY"),
        "pushplus_token":("PUSHPLUS_TOKEN",),
        "pushplus_channel":("PUSHPLUS_CHANNEL",),
        "qq_email":("QQ_EMAIL",),
        "qq_smtp_auth":("QQ_SMTP_AUTH",),
        "delivery_method":("STOCK_DELIVERY_METHOD","DELIVERY_METHOD"),
        "report_public_dir":("REPORT_PUBLIC_DIR",),
        "report_url_base":("REPORT_URL_BASE",),
    }
    for key,names in env_map.items():
        if not str(cfg.get(key,"") or "").strip():
            for name in names:
                val=os.environ.get(name,"").strip()
                if val:
                    cfg[key]=val
                    break
    if not str(cfg.get("delivery_method","") or "").strip():
        if str(cfg.get("serverchan_sendkey","") or "").strip():
            cfg["delivery_method"]="serverchan"
        elif str(cfg.get("pushplus_token","") or "").strip():
            cfg["delivery_method"]="pushplus"
        elif str(cfg.get("qq_email","") or "").strip() and str(cfg.get("qq_smtp_auth","") or "").strip():
            cfg["delivery_method"]="email"
    return cfg

def send_smtp(subject, md_body, html_path):
    """用 QQ 邮箱 SMTP 直发带 HTML 附件的邮件（Python 自编码，零转录、零损坏）。"""
    cfg=load_cfg()
    user=cfg.get("qq_email",""); auth=cfg.get("qq_smtp_auth","")
    if not(user and auth):
        print("  [SMTP] 未配置 qq_email/qq_smtp_auth，跳过。"); return False
    try:
        msg=MIMEMultipart()
        msg["From"]=user; msg["To"]=user; msg["Subject"]=subject
        msg.attach(MIMEText(md_body,"plain","utf-8"))
        if html_path:
            with open(html_path,"rb") as f:
                part=MIMEBase("application","octet-stream"); part.set_payload(f.read())
            encoders.encode_base64(part)
            part.add_header("Content-Disposition","attachment",filename=("utf-8","",os.path.basename(html_path)))
            msg.attach(part)
        with smtplib.SMTP_SSL("smtp.qq.com",465,context=VERIFY_CTX,timeout=20) as s:
            s.login(user,auth); s.send_message(msg)
        print("  [SMTP] 已发送至",user); return True
    except Exception as e:
        print("  [SMTP] 失败:",e); return False

STATE_PATH=os.path.join(os.path.dirname(os.path.abspath(__file__)),"state.json")

def load_state():
    try:
        return json.load(open(STATE_PATH,encoding="utf-8"))
    except Exception:
        return {}

def save_state(state):
    with open(STATE_PATH,"w",encoding="utf-8") as f: json.dump(state,f,ensure_ascii=False,indent=2)

def state_path_for(mode):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),f"state_{mode}.json")

def load_last_date(mode):
    p=state_path_for(mode)
    if os.path.exists(p):
        try:
            d=json.load(open(p,encoding="utf-8"))
            return d.get("last_date") or d.get(mode) or ""
        except Exception:
            return ""
    return load_state().get(mode,"")

def save_last_date(mode, td):
    with open(state_path_for(mode),"w",encoding="utf-8") as f:
        json.dump({"mode":mode,"last_date":td},f,ensure_ascii=False,indent=2)

def _render_pages_index(pub_dir):
    docs_dir=os.path.dirname(os.path.abspath(pub_dir))
    rel_dir=os.path.relpath(os.path.abspath(pub_dir),docs_dir).replace("\\","/").strip("/")
    prefix=(rel_dir+"/") if rel_dir and rel_dir!="." else ""
    files=os.listdir(pub_dir) if os.path.isdir(pub_dir) else []
    a_files=sorted([fn for fn in files if re.match(r"^a-\d{4}-\d{2}-\d{2}\.html$",fn)],reverse=True)
    u_files=sorted([fn for fn in files if re.match(r"^us-\d{4}-\d{2}-\d{2}\.html$",fn)],reverse=True)
    def item_list(items, label):
        if not items:
            return '<li class="empty">暂无报告</li>'
        return "".join(f'<li><a href="{prefix}{fn}">{label} {fn.split("-",1)[1][:-5]}</a></li>' for fn in items)
    latest_a=f'<a class="btn" href="{prefix}latest-a.html">最新 A股报告</a>' if "latest-a.html" in files else ""
    latest_u=f'<a class="btn" href="{prefix}latest-us.html">最新 美股报告</a>' if "latest-us.html" in files else ""
    idx_html=f'''<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>每日金融分析</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
body{{background:#f4f6fa;color:#1a3a4a;padding:18px}}
.wrap{{max-width:860px;margin:0 auto}}
header{{background:linear-gradient(135deg,#1a3a4a,#2d6a4f);color:#fff;border-radius:14px;padding:20px;margin-bottom:16px}}
header h1{{font-size:20px;margin-bottom:8px}}
.btns{{display:flex;gap:10px;flex-wrap:wrap;margin-top:10px}}
.btn{{background:rgba(255,255,255,.18);color:#fff;text-decoration:none;padding:8px 14px;border-radius:8px;font-size:14px;font-weight:600}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
section{{background:#fff;border-radius:12px;padding:16px;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
h2{{font-size:16px;margin-bottom:10px;border-left:4px solid #7EC8E3;padding-left:8px}}
ul{{list-style:none}} li{{border-bottom:1px solid #eef1f5;padding:8px 0}} li:last-child{{border-bottom:none}}
a{{color:#1a3a4a;text-decoration:none}} a:hover{{text-decoration:underline}} .empty{{color:#888;font-size:13px}}
@media(max-width:640px){{.grid{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">
<header><h1>📊 每日金融分析</h1><div>A股 / 美股每日复盘带图完整版</div><div class="btns">{latest_a}{latest_u}</div></header>
<div class="grid">
<section><h2>🇨🇳 A股历史报告</h2><ul>{item_list(a_files,"A股")}</ul></section>
<section><h2>🇺🇸 美股历史报告</h2><ul>{item_list(u_files,"美股")}</ul></section>
</div></div></body></html>'''
    with open(os.path.join(docs_dir,"index.html"),"w",encoding="utf-8") as f:
        f.write(idx_html)

def publish_public_html(pub_dir, mode, td, html_path):
    """复制报告到公开目录（带日期 + latest），保留最近 30 期并刷新 index.html。"""
    os.makedirs(pub_dir,exist_ok=True)
    name=f"{mode}-{td}.html"
    shutil.copyfile(html_path,os.path.join(pub_dir,name))
    shutil.copyfile(html_path,os.path.join(pub_dir,f"latest-{mode}.html"))
    pat=re.compile(rf"^{re.escape(mode)}-\d{{4}}-\d{{2}}-\d{{2}}\.html$")
    dated=sorted([fn for fn in os.listdir(pub_dir) if pat.match(fn)],reverse=True)
    for old in dated[30:]:
        try:
            os.remove(os.path.join(pub_dir,old))
        except OSError:
            pass
    _render_pages_index(pub_dir)
    return name

def push(title, md, html_path=None):
    """按 delivery_method 选主通道（serverchan / pushplus / email），失败自动改走 QQ 邮箱。"""
    primary=load_cfg().get("delivery_method","pushplus")
    senders={"serverchan":lambda:send_serverchan(title,md),
             "pushplus":lambda:deliver(title,md),
             "email":lambda:send_smtp(title,md,html_path)}
    order=[primary,"email"] if primary!="email" else ["email"]
    for method in order:
        if method in senders and senders[method](): return True
    return False

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--mode",default="both",choices=["a","us","both"]); ap.add_argument("--deliver",action="store_true")
    ap.add_argument("--force",action="store_true",help="同一交易日已推送过也再推一次")
    ap.add_argument("--prepare-only",action="store_true",help="生成报告并发布公开HTML，暂存待推送文件但不立即发送")
    ap.add_argument("--deliver-pending",default="",help="发送 --prepare-only 生成的待推送 JSON 文件")
    args=ap.parse_args()
    if args.deliver_pending:
        p=json.load(open(args.deliver_pending,encoding="utf-8"))
        ok=push(p["title"],p["md"],p.get("html_path"))
        print("  推送结果:", "成功" if ok else "未送达")
        if ok:
            save_last_date(p["mode"],p["td"])
        try:
            os.remove(args.deliver_pending)
        except OSError:
            pass
        sys.exit(0 if ok else 1)

    script_dir=os.path.dirname(os.path.abspath(__file__))
    out_dir=os.path.join(script_dir,"daily-review"); os.makedirs(out_dir,exist_ok=True)
    modes=[args.mode] if args.mode!="both" else ["a","us"]
    failed=False
    for m in modes:
        kind="A股" if m=="a" else "美股"
        pending_path=os.path.join(script_dir,f".pending_{m}.json")
        try:
            print(f"===== 生成 {kind} 报告 =====")
            if m=="a":
                td,html,md=build_a_report()
            else:
                td,html,md=build_us_report()
            path=os.path.join(out_dir,f"每日金融分析_{kind}_{td.replace('-','')}.html")
            with open(path,"w",encoding="utf-8") as f: f.write(html)
            print("  已生成:",path)
            # 同时输出 md 摘要，供邮件/IM 推送读取
            md_path=os.path.join(out_dir,f"每日金融分析_{kind}_{td.replace('-','')}.md")
            with open(md_path,"w",encoding="utf-8") as f: f.write(md)
            print("  已生成摘要:",md_path)
            if (args.deliver or args.prepare_only) and not args.force and load_last_date(m)==td:
                # 休市日（周末/节假日）拿到的还是上一交易日数据，已推过就不再重复
                print(f"  {td} 已推送过（休市日），跳过。")
                if args.prepare_only and os.path.exists(pending_path):
                    os.remove(pending_path)
                continue
            if args.prepare_only:
                cfg=load_cfg(); push_md=md; public_url=""
                if cfg.get("report_public_dir") and cfg.get("report_url_base"):
                    name=publish_public_html(cfg["report_public_dir"],m,td,path)
                    public_url=f"{cfg['report_url_base'].rstrip('/')}/{name}"
                    push_md=md+f"\n[📈 点这里看带图完整版]({public_url})"
                print(push_md)
                with open(pending_path,"w",encoding="utf-8") as f:
                    json.dump({"mode":m,"kind":kind,"td":td,"title":f"每日金融分析·{kind} {td}",
                               "md":push_md,"html_path":path,"public_url":public_url},f,ensure_ascii=False,indent=2)
            elif args.deliver:
                cfg=load_cfg(); push_md=md
                if cfg.get("report_public_dir") and cfg.get("report_url_base"):
                    # 复制一份英文文件名的网页版到对外目录，推送里附上链接（中文文件名放 URL 里容易坏）
                    name=publish_public_html(cfg["report_public_dir"],m,td,path)
                    push_md=md+f"\n[📈 点这里看带图完整版]({cfg['report_url_base'].rstrip('/')}/{name})"
                print(push_md)
                ok=push(f"每日金融分析·{kind} {td}",push_md,path)
                print("  推送结果:", "成功" if ok else "未送达")
                if ok:
                    save_last_date(m,td)
                else:
                    failed=True
            else:
                print("  （未启用 --deliver，仅本地保存）")
        except Exception as e:
            failed=True
            print(f"  [错误] {kind} 生成/推送失败:", repr(e))
            import traceback; traceback.print_exc()
            if args.prepare_only and os.path.exists(pending_path):
                try: os.remove(pending_path)
                except OSError: pass
            if args.deliver:
                push(f"每日金融分析·{kind} 生成失败",f"今天的{kind}报告没有生成出来：\n{e!r}\n请查看服务器日志。")
    if failed:
        sys.exit(1)

if __name__=="__main__":
    main()
