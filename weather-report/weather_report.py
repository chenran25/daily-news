# -*- coding: utf-8 -*-
"""
每晚推送第二天的天气与穿衣/口罩建议（默认成都）。
数据源（公开、无需鉴权）：Open-Meteo 天气预报 + 空气质量（CAMS 模型）
  体感温度用 Open-Meteo 的 apparent_temperature，已综合气温、湿度、风速和日照
  空气质量按国标 HJ 633 由 PM2.5 / PM10 日均值换算 AQI（美标 AQI 数值偏高，不直接用）
用法:
  python weather_report.py            # 只打印，不推送
  python weather_report.py --deliver  # 打印并推送（Server酱，失败改发 QQ 邮箱）
"""
import argparse, datetime, http.client, json, os, re, smtplib, socket, ssl, struct, sys, urllib.parse, urllib.request
from email.mime.text import MIMEText

HERE = os.path.dirname(os.path.abspath(__file__))
CTX = ssl.create_default_context()
WEEK = "一二三四五六日"
FALLBACK_DNS = ("9.9.9.9", "1.1.1.1")
OPEN_METEO_FALLBACK_IPS = ("157.90.83.168", "188.40.99.226", "152.53.84.73")

def load_cfg():
    cfg = {}
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f) or {}
    except Exception:
        cfg = {}
    env_map = {
        "serverchan_sendkey": ("SERVER_CHAN_KEY", "SERVERCHAN_SENDKEY"),
        "qq_email": ("QQ_EMAIL",),
        "qq_smtp_auth": ("QQ_SMTP_AUTH",),
        "city": ("WEATHER_CITY",),
    }
    for key, names in env_map.items():
        if not str(cfg.get(key, "") or "").strip():
            for name in names:
                val = os.environ.get(name, "").strip()
                if val:
                    cfg[key] = val
                    break
    for key, name in (("latitude", "WEATHER_LAT"), ("longitude", "WEATHER_LON")):
        if cfg.get(key) in (None, ""):
            val = os.environ.get(name, "").strip()
            if val:
                try:
                    cfg[key] = float(val)
                except ValueError:
                    pass
    return cfg

def _skip_dns_name(data, off):
    while off < len(data):
        n = data[off]
        if n == 0:
            return off + 1
        if (n & 0xC0) == 0xC0:
            return off + 2
        off += 1 + n
    return off

def _dns_a_udp(host, server, timeout=3):
    """Query IPv4 A records over UDP directly from a fallback DNS resolver."""
    txid = int.from_bytes(os.urandom(2), "big")
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in host.strip(".").split(".")) + b"\x00"
    pkt = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", 1, 1)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(pkt, (server, 53))
            data, _ = sock.recvfrom(1024)
        if len(data) < 12 or struct.unpack("!H", data[:2])[0] != txid:
            return []
        _, _, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", data[:12])
        off = 12
        for _ in range(qdcount):
            off = _skip_dns_name(data, off) + 4
        ips = []
        for _ in range(ancount):
            off = _skip_dns_name(data, off)
            if off + 10 > len(data):
                break
            rtype, rclass, _, rdlen = struct.unpack("!HHIH", data[off:off + 10])
            off += 10
            if off + rdlen > len(data):
                break
            if rtype == 1 and rclass == 1 and rdlen == 4:
                ips.append(socket.inet_ntoa(data[off:off + 4]))
            off += rdlen
        return ips
    except (OSError, ValueError, struct.error):
        return []

def _alt_ips(host):
    """Collect non-default candidate IPv4s for Open-Meteo endpoints."""
    ips = []
    for dns in FALLBACK_DNS:
        ips.extend(_dns_a_udp(host, dns))
    if host == "api.open-meteo.com":
        try:
            for info in socket.getaddrinfo("air-quality-api.open-meteo.com", 443, socket.AF_INET):
                ips.append(info[4][0])
        except OSError:
            pass
        ips.extend(OPEN_METEO_FALLBACK_IPS)
    return list(dict.fromkeys(ips))

class _SNIHTTPSConnection(http.client.HTTPSConnection):
    """Connect TCP to an explicit IP while validating TLS/SNI against sni_host."""
    def __init__(self, ip, sni_host, port=443, timeout=10, context=None):
        super().__init__(ip, port=port, timeout=timeout, context=context)
        self._sni_host = sni_host

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(sock, server_hostname=self._sni_host)

def _get_json_via_ip(host, port, path, ip, timeout=10):
    conn = _SNIHTTPSConnection(ip, host, port=port, timeout=timeout, context=CTX)
    try:
        conn.request("GET", path, headers={"Host": host, "Connection": "close"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} via {ip}")
        return json.loads(body)
    finally:
        conn.close()

def get_json(url, params, tries=2):
    full_url = url + "?" + urllib.parse.urlencode(params)
    last = None
    try:
        with urllib.request.urlopen(full_url, timeout=10, context=CTX) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        last = e

    parts = urllib.parse.urlsplit(full_url)
    host = parts.hostname or ""
    if parts.scheme == "https" and host.endswith(".open-meteo.com"):
        port = parts.port or 443
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        try:
            sys_ips = {info[4][0] for info in socket.getaddrinfo(host, port, socket.AF_INET)}
        except OSError:
            sys_ips = set()
        for ip in _alt_ips(host):
            if ip in sys_ips:
                continue
            try:
                return _get_json_via_ip(host, port, path, ip, timeout=10)
            except Exception as e:
                last = e

    for _ in range(max(0, tries - 1)):
        try:
            with urllib.request.urlopen(full_url, timeout=15, context=CTX) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
    raise last

# ---------------- 取数 ----------------
def fetch(lat, lon):
    common = {"latitude": lat, "longitude": lon, "timezone": "Asia/Shanghai", "forecast_days": 2}
    w = get_json("https://api.open-meteo.com/v1/forecast", dict(common,
        hourly="temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,precipitation_probability,precipitation,uv_index,weather_code",
        daily="weather_code,temperature_2m_max,temperature_2m_min,apparent_temperature_max,apparent_temperature_min,"
              "precipitation_probability_max,precipitation_sum,uv_index_max,wind_speed_10m_max,sunrise,sunset"))
    a = get_json("https://air-quality-api.open-meteo.com/v1/air-quality", dict(common, hourly="pm2_5,pm10"))
    return w, a

def hours_of(block, day):
    """把逐小时数据按"当天 0-23 点"切出来：{小时: {字段: 值}}"""
    out = {}
    for i, t in enumerate(block["time"]):
        if t.startswith(day):
            out[int(t[11:13])] = {k: v[i] for k, v in block.items() if k != "time"}
    return out

# ---------------- 换算 ----------------
WMO = {0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇", 51: "小毛毛雨", 53: "毛毛雨", 55: "较强毛毛雨",
       56: "冻毛毛雨", 57: "冻毛毛雨", 61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨", 71: "小雪", 73: "中雪",
       75: "大雪", 77: "米雪", 80: "阵雨", 81: "较强阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪", 95: "雷阵雨",
       96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹"}

def iaqi(c, bps):
    """国标分段线性：bps 为 [(浓度上限, IAQI 上限), ...]"""
    lo_c, lo_i = 0, 0
    for hi_c, hi_i in bps:
        if c <= hi_c:
            return lo_i + (hi_i - lo_i) * (c - lo_c) / (hi_c - lo_c)
        lo_c, lo_i = hi_c, hi_i
    return 500

PM25 = [(35, 50), (75, 100), (115, 150), (150, 200), (250, 300), (350, 400), (500, 500)]
PM10 = [(50, 50), (150, 100), (250, 150), (350, 200), (420, 300), (500, 400), (600, 500)]

def aqi_level(aqi):
    for top, name in ((50, "优"), (100, "良"), (150, "轻度污染"), (200, "中度污染"), (300, "重度污染")):
        if aqi <= top:
            return name
    return "严重污染"

def spans(hours):
    """[7, 8, 9, 20] -> "7-10点、20点前后\""""
    out, start = [], None
    for i, h in enumerate(hours):
        start = h if start is None else start
        if i + 1 == len(hours) or hours[i + 1] != h + 1:
            out.append(f"{start}点前后" if start == h else f"{start}-{h + 1}点")
            start = None
    return "、".join(out)

def hum_text(h, feel):
    if h < 40: return "干燥，注意补水"
    if h <= 70: return "舒适"
    if feel < 15: return "潮湿，显得阴冷"
    if feel >= 26: return "潮湿，显得闷热"
    return "偏潮湿"

def uv_text(uv):
    if uv < 3: return "弱，不用防晒"
    if uv < 6: return "中等"
    if uv < 8: return "强，要防晒"
    if uv < 11: return "很强，涂防晒戴帽子"
    return "极强，尽量避开中午"

def wind_text(kmh):
    if kmh < 6: return "几乎无风"
    if kmh < 12: return "微风"
    if kmh < 20: return "和风"
    if kmh < 29: return "风较大"
    return "大风"

# 穿衣档位按"体感温度"划分，从热到冷
LEVELS = [
    (28, "短袖 + 短裤/薄裙，选透气速干的"),
    (23, "短袖或薄长袖"),
    (18, "长袖T恤/衬衫"),
    (13, "长袖 + 薄外套（卫衣、夹克、薄针织都行）"),
    (8, "毛衣/厚卫衣 + 夹克或风衣"),
    (3, "厚外套、大衣或薄羽绒服"),
    (-2, "羽绒服"),
    (-99, "厚羽绒服 + 保暖内衣，帽子围巾手套都戴上"),
]
JACKET = {1: "薄长袖", 2: "薄外套", 3: "薄外套", 4: "厚一点的外套", 5: "大衣或薄羽绒", 6: "羽绒服", 7: "更厚的羽绒"}

def level(feel):
    for i, (low, _) in enumerate(LEVELS):
        if feel >= low:
            return i
    return len(LEVELS) - 1

# ---------------- 生成 ----------------
def build(cfg):
    city = cfg.get("city", "成都")
    w, a = fetch(cfg.get("latitude", 30.66), cfg.get("longitude", 104.07))
    d = w["daily"]
    day = d["time"][1]  # 明天
    D = {k: v[1] for k, v in d.items()}
    H = hours_of(w["hourly"], day)
    A = hours_of(a["hourly"], day)
    date = datetime.date.fromisoformat(day)
    when = f"{date.month}月{date.day}日 周{WEEK[date.weekday()]}"

    # 空气质量：国标 AQI 用日均浓度
    pm25 = [v["pm2_5"] for v in A.values() if v.get("pm2_5") is not None]
    pm10 = [v["pm10"] for v in A.values() if v.get("pm10") is not None]
    pm25_avg = sum(pm25) / len(pm25) if pm25 else 0
    pm10_avg = sum(pm10) / len(pm10) if pm10 else 0
    aqi = round(max(iaqi(pm25_avg, PM25), iaqi(pm10_avg, PM10)))
    air = aqi_level(aqi)
    pm25_peak = max(pm25) if pm25 else 0
    # 出门时段里 PM2.5 超过轻度污染线（75）的小时，日均不高时也提醒
    dirty_hours = [h for h in range(7, 23) if (A.get(h, {}).get("pm2_5") or 0) > 75]

    # 体感：出门时段（7-22 点）最冷、白天（10-17 点）平均
    out_hours = [h for h in range(7, 23) if h in H]
    day_hours = [h for h in range(10, 18) if h in H]
    feel = {h: H[h]["apparent_temperature"] for h in out_hours}
    cold_h = min(feel, key=feel.get)
    day_feel = sum(H[h]["apparent_temperature"] for h in day_hours) / len(day_hours)
    day_hum = sum(H[h]["relative_humidity_2m"] for h in day_hours) / len(day_hours)
    max_wind = max(H[h]["wind_speed_10m"] for h in out_hours)
    rain_hours = [h for h in out_hours if (H[h]["precipitation_probability"] or 0) >= 50]

    # 主穿搭看白天体感，早晚更冷一档就提示加衣
    main, cold = level(day_feel), level(feel[cold_h])
    outfit = LEVELS[main][1]
    tips = []
    if cold > main:
        tips.append(f"{cold_h}点前后体感最低 {feel[cold_h]:.0f}℃，早晚出门加一件{JACKET.get(cold, '外套')}")
    if D["temperature_2m_max"] - D["temperature_2m_min"] >= 8:
        tips.append("昼夜温差大，内薄外厚方便穿脱")
    if day_hum >= 80 and day_feel < 15:
        tips.append("湿度大会显得更阴冷，外套选防风、贴身一点的")
    if day_hum >= 70 and day_feel >= 26:
        tips.append("又热又潮会闷，选吸汗透气的面料")
    if max_wind >= 20:
        tips.append("风比较大，外套选防风的")
    if rain_hours or (D["precipitation_probability_max"] or 0) >= 50:
        tips.append("可能下雨，外套选防水的，鞋子别穿怕湿的")

    # 体感为什么和气温不一样
    def why(h):
        t, f = H[h]["temperature_2m"], H[h]["apparent_temperature"]
        diff = f - t
        if abs(diff) < 1.5:
            return "体感和气温差不多"
        causes = []
        if diff < 0:
            if H[h]["wind_speed_10m"] >= 12: causes.append("有风带走热量")
            if H[h]["relative_humidity_2m"] >= 80 and t < 18: causes.append("空气潮湿显得阴冷")
        else:
            if H[h]["relative_humidity_2m"] >= 65 and t >= 24: causes.append("湿度高汗不容易干，觉得闷")
            if (H[h]["uv_index"] or 0) >= 4: causes.append("太阳晒")
        cause = "，".join(causes) or ("有风或潮湿" if diff < 0 else "日照或闷热")
        return f"体感比气温{'低' if diff < 0 else '高'} {abs(diff):.0f}℃（{cause}）"

    # 口罩
    if aqi <= 100 and dirty_hours:
        mask = (f"全天整体还行，但 {spans(dirty_hours)} PM2.5 偏高，"
                "这时候通勤或在外面久待可以戴个口罩")
    elif aqi <= 100:
        mask = "不用戴口罩"
    elif aqi <= 150:
        mask = "通勤、在外面待得久建议戴口罩，敏感人群一定戴"
    elif aqi <= 200:
        mask = "建议戴 KN95/N95 口罩，户外运动改到室内"
    else:
        mask = "一定戴 KN95/N95 口罩，尽量少出门，在家开空气净化器"

    others = []
    if rain_hours:
        others.append(f"☂️ {spans(rain_hours)}降雨概率较高，带伞")
    elif (D["precipitation_probability_max"] or 0) >= 30:
        others.append(f"☂️ 有 {D['precipitation_probability_max']}% 的概率下雨，包里放把伞")
    uv = D["uv_index_max"] or 0
    if uv >= 8: others.append(f"🧴 紫外线很强（{uv:.0f}），出门涂防晒、戴帽子")
    elif uv >= 6: others.append(f"🧴 紫外线较强（{uv:.0f}），在外面久了要防晒")
    if aqi > 150: others.append("🏋️ 空气不好，健身选室内")
    elif rain_hours: others.append("🏋️ 有雨，户外运动注意路滑")
    else: others.append("🏋️ 适合正常出门和运动")

    sky = WMO.get(D["weather_code"], "多云")
    # 日天气码取的是全天最坏情况，降雨概率不高时别说得太绝对
    if D["weather_code"] >= 51 and (D["precipitation_probability_max"] or 0) < 40:
        sky = f"多云，可能有{sky}"
    rain_max = D["precipitation_probability_max"] or 0
    t_min, t_max = D["temperature_2m_min"], D["temperature_2m_max"]
    f_min, f_max = D["apparent_temperature_min"], D["apparent_temperature_max"]
    wear = re.split("[，（(]", outfit)[0]
    daylight = (datetime.datetime.fromisoformat(D["sunset"]) - datetime.datetime.fromisoformat(D["sunrise"])).seconds / 3600
    morning, noon = why(8), why(13)
    feel_note = f"早上和中午{morning}" if morning == noon else f"早上{morning}，中午{noon}"

    # 顶部一眼看完的三件事
    mask_short = ("不用戴" if aqi <= 100 and not dirty_hours else f"{spans(dirty_hours)}可戴" if aqi <= 100
                  else "建议戴" if aqi <= 150 else "要戴 KN95")
    umbrella = "要带" if rain_hours or rain_max >= 50 else "备一把" if rain_max >= 30 else "不用带"

    # 总表：一行一项，最后一列是一句话解读
    table = [
        ("☁️ 天气", sky, "不影响出门" if rain_max < 30 else "出门留意下雨"),
        ("🌡️ 气温", f"{t_min:.0f} ~ {t_max:.0f}℃", f"昼夜差 {t_max - t_min:.0f}℃"),
        ("🧍 体感", f"**{f_min:.0f} ~ {f_max:.0f}℃**", f"{cold_h}点最冷，{feel[cold_h]:.0f}℃"),
        ("💧 湿度", f"{day_hum:.0f}%", hum_text(day_hum, day_feel)),
        ("🍃 风", f"{D['wind_speed_10m_max']:.0f} km/h", wind_text(D["wind_speed_10m_max"])),
        ("🌧️ 降雨概率", f"{rain_max:.0f}%", "要带伞" if umbrella == "要带" else "大概率不下" if rain_max < 30 else "有可能下"),
        ("☀️ 紫外线", f"{D['uv_index_max'] or 0:.0f}", uv_text(D["uv_index_max"] or 0)),
        ("🫁 空气质量", f"**{air}**", f"AQI {aqi}"),
        ("🌫️ PM2.5", f"{pm25_avg:.0f} µg/m³", f"日均｜最高 {pm25_peak:.0f}"),
        ("🏭 PM10", f"{pm10_avg:.0f} µg/m³", "日均"),
        ("🌅 日出 / 日落", f"{D['sunrise'][11:]} / {D['sunset'][11:]}", f"白天约 {daylight:.1f} 小时"),
    ]
    periods = []
    for h, name in ((8, "🌄 早 8点"), (13, "🏙️ 午 1点"), (18, "🌆 傍晚 6点"), (21, "🌙 晚 9点")):
        if h in H:
            x = H[h]
            periods.append(f"| {name} | {x['temperature_2m']:.0f}℃ | **{x['apparent_temperature']:.0f}℃** | {x['relative_humidity_2m']:.0f}% "
                           f"| {x['precipitation_probability'] or 0:.0f}% | {A.get(h, {}).get('pm2_5') or 0:.0f} |")

    title = f"明天{city} {sky} 体感{f_min:.0f}~{f_max:.0f}℃ {air} 穿{wear}"
    md = "\n".join([
        f"## 🌤 明天 {when} · {city}",
        "",
        f"> 👕 **{wear}**　😷 **口罩{mask_short}**　☂️ **伞{umbrella}**",
        "",
        "| 项目 | 明天 | 解读 |",
        "|:--|:--|:--|",
        *[f"| {k} | {v} | {n} |" for k, v, n in table],
        "",
        "#### ⏰ 分时段",
        "| 时段 | 气温 | 体感 | 湿度 | 降雨 | PM2.5 |",
        "|:--|:--|:--|:--|:--|:--|",
        *periods,
        "",
        f"体感解读：{feel_note}。",
        "",
        "---",
        "#### 👕 穿衣建议",
        f"**{outfit}**",
        *[f"- {t}" for t in tips],
        "",
        "#### 😷 口罩与出行",
        f"- {mask}",
        *[f"- {o}" for o in others],
        "",
        "---",
        "#### 📖 参数说明",
        "- **体感温度**：把气温、湿度、风和日照合在一起后，人实际感觉到的冷热。同样 15℃，潮湿有风会像 12℃，晴天无风会像 17℃，**穿衣按体感来**。",
        "- **湿度**：40% 以下干燥，40–70% 舒适，70% 以上潮湿。天冷时潮湿更显阴冷，天热时更显闷。",
        "- **风速**：6 km/h 以下几乎无风，6–12 微风，12–20 和风，20 以上风较大，会明显带走体温。",
        "- **降雨概率**：这个时段下雨的可能性。50% 以上建议带伞，30–50% 包里备一把。",
        "- **紫外线指数**：0–2 弱，3–5 中等，6–7 强（要防晒），8–10 很强，11 以上极强。",
        "- **AQI 空气质量指数**：国标综合 PM2.5、PM10 等污染物算出，取最差那一项。0–50 优，51–100 良，"
        "101–150 轻度污染，151–200 中度，201–300 重度，300 以上严重。",
        "- **PM2.5**：直径 2.5 微米以下的细颗粒物，能吸进肺里，是**要不要戴口罩主要看的指标**。日均 35 以下优，75 以下良，超过 75 开始算污染。",
        "- **PM10**：直径 10 微米以下的可吸入颗粒物，主要是扬尘、花粉。日均 50 以下优，150 以下良。",
        "",
        "<sub>数据：Open-Meteo 预报 + CAMS 空气质量模型（AQI 按国标换算），模型预报仅供参考。</sub>",
    ])
    return title, md

# ---------------- 推送 ----------------
def send_serverchan(cfg, title, md):
    key = cfg.get("serverchan_sendkey", "").strip()
    if not key:
        print("  [Server酱] 未配置 serverchan_sendkey，跳过。"); return False
    m = re.match(r"sctp(\d+)t", key)
    url = f"https://{m.group(1)}.push.ft07.com/send/{key}.send" if m else f"https://sctapi.ftqq.com/{key}.send"
    body = urllib.parse.urlencode({"title": title, "desp": md}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        resp = json.loads(urllib.request.urlopen(req, timeout=15, context=CTX).read().decode("utf-8", "ignore"))
        print("  [Server酱]", resp.get("message") or resp.get("data", {}).get("error") or resp)
        return resp.get("code") == 0
    except Exception as e:
        print("  [Server酱] 失败:", e); return False

def send_smtp(cfg, title, md):
    user, auth = cfg.get("qq_email", ""), cfg.get("qq_smtp_auth", "")
    if not (user and auth):
        print("  [SMTP] 未配置，跳过。"); return False
    try:
        msg = MIMEText(md, "plain", "utf-8")
        msg["From"] = user; msg["To"] = user; msg["Subject"] = title
        with smtplib.SMTP_SSL("smtp.qq.com", 465, context=CTX, timeout=20) as s:
            s.login(user, auth); s.send_message(msg)
        print("  [SMTP] 已发送至", user); return True
    except Exception as e:
        print("  [SMTP] 失败:", e); return False

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--deliver", action="store_true")
    args = ap.parse_args()
    cfg = load_cfg()
    try:
        title, md = build(cfg)
    except Exception as e:
        print("[错误] 天气生成失败:", repr(e))
        if args.deliver:
            send_serverchan(cfg, "明天天气生成失败", f"天气预报没有取到：{e!r}\n\n请查看服务器日志。")
        sys.exit(1)
    print(title); print(md)
    if args.deliver:
        ok = send_serverchan(cfg, title, md) or send_smtp(cfg, title, md)
        print("推送结果:", "成功" if ok else "未送达")
        if not ok: sys.exit(1)

if __name__ == "__main__":
    main()
