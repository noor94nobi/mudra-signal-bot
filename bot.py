import os
import asyncio
import aiohttp
import json
from datetime import datetime, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes
from telegram.constants import ParseMode

# ─────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
BINANCE_BASE = "https://fapi.binance.com"  # Futures API

COINS = [
    "BTCUSDT","ETHUSDT","BNBUSDT","SOLUSDT","XRPUSDT",
    "DOGEUSDT","ADAUSDT","AVAXUSDT","DOTUSDT","MATICUSDT",
    "LINKUSDT","LTCUSDT","UNIUSDT","ATOMUSDT","APTUSDT",
    "ARBUSDT","OPUSDT","SUIUSDT","INJUSDT","TIAUSDT",
    "JUPUSDT","WIFUSDT","PEPEUSDT","TONUSDT","NEARUSDT",
    "FTMUSDT","GMXUSDT","DYDXUSDT","AAVEUSDT","MKRUSDT"
]

TIMEFRAMES = {
    "1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m"
}

# Per-user state
user_state = {}
auto_jobs = {}

# ─────────────────────────────────────────
# BINANCE DATA FETCHER
# ─────────────────────────────────────────
async def get_klines(symbol, interval, limit=100):
    url = f"{BINANCE_BASE}/fapi/v1/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    async with aiohttp.ClientSession() as s:
        async with s.get(url, params=params) as r:
            return await r.json()

async def get_ticker(symbol):
    url = f"{BINANCE_BASE}/fapi/v1/ticker/24hr"
    params = {"symbol": symbol}
    async with aiohttp.ClientSession() as s:
        async with s.get(url, params=params) as r:
            return await r.json()

async def get_orderbook(symbol):
    url = f"{BINANCE_BASE}/fapi/v1/depth"
    params = {"symbol": symbol, "limit": 20}
    async with aiohttp.ClientSession() as s:
        async with s.get(url, params=params) as r:
            return await r.json()

# ─────────────────────────────────────────
# ICT ANALYSIS ENGINE
# ─────────────────────────────────────────
def analyze_candles(klines):
    if not klines or len(klines) < 10:
        return None

    candles = []
    for k in klines:
        candles.append({
            "open":  float(k[1]),
            "high":  float(k[2]),
            "low":   float(k[3]),
            "close": float(k[4]),
            "vol":   float(k[5])
        })

    c = candles  # shorthand
    last = c[-1]
    prev = c[-2]
    prev2 = c[-3]

    # ── RSI (14) ──
    gains, losses = [], []
    for i in range(1, 15):
        diff = c[-i]["close"] - c[-i-1]["close"]
        (gains if diff > 0 else losses).append(abs(diff))
    avg_gain = sum(gains)/14 if gains else 0.0001
    avg_loss = sum(losses)/14 if losses else 0.0001
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))

    # ── EMA 20 / 50 ──
    def ema(period):
        k_mult = 2 / (period + 1)
        e = c[-period]["close"]
        for i in range(-period+1, 0):
            e = c[i]["close"] * k_mult + e * (1 - k_mult)
        return e

    ema20 = ema(20)
    ema50 = ema(min(50, len(c)-1))

    # ── Market Structure ──
    highs = [x["high"] for x in c[-20:]]
    lows  = [x["low"]  for x in c[-20:]]
    hh = highs[-1] > max(highs[:-1])   # Higher High
    ll = lows[-1]  < min(lows[:-1])    # Lower Low
    hl = lows[-1]  > min(lows[:-4])    # Higher Low
    lh = highs[-1] < max(highs[:-4])   # Lower High

    if hh and hl:
        structure = "BULLISH"
    elif ll and lh:
        structure = "BEARISH"
    else:
        structure = "SIDEWAYS"

    # ── Fair Value Gap (FVG) ──
    fvg_bull = prev2["high"] < last["low"]   # Bullish FVG
    fvg_bear = prev2["low"]  > last["high"]  # Bearish FVG

    # ── Order Block ──
    ob_bull = (prev["close"] < prev["open"] and
               last["close"] > prev["high"])  # Bullish OB
    ob_bear = (prev["close"] > prev["open"] and
               last["close"] < prev["low"])   # Bearish OB

    # ── Candlestick Patterns ──
    body = abs(last["close"] - last["open"])
    upper_wick = last["high"] - max(last["close"], last["open"])
    lower_wick = min(last["close"], last["open"]) - last["low"]
    total_range = last["high"] - last["low"] + 0.00001

    pattern = "No Pattern"
    if lower_wick > body * 2 and upper_wick < body * 0.5:
        pattern = "🔨 Hammer (Bullish)"
    elif upper_wick > body * 2 and lower_wick < body * 0.5:
        pattern = "💫 Shooting Star (Bearish)"
    elif (last["close"] > last["open"] and
          prev["close"] < prev["open"] and
          last["close"] > prev["open"] and
          last["open"] < prev["close"]):
        pattern = "📈 Bullish Engulfing"
    elif (last["close"] < last["open"] and
          prev["close"] > prev["open"] and
          last["close"] < prev["open"] and
          last["open"] > prev["close"]):
        pattern = "📉 Bearish Engulfing"
    elif body / total_range < 0.15:
        pattern = "🕯 Doji (Indecision)"
    elif (abs(last["close"] - prev["close"]) / total_range < 0.1 and
          last["high"] < prev["high"] and last["low"] > prev["low"]):
        pattern = "📦 Inside Bar"

    # ── Liquidity / Stop Hunt ──
    sweep_high = last["high"] > max(highs[-10:-1]) and last["close"] < max(highs[-10:-1])
    sweep_low  = last["low"]  < min(lows[-10:-1])  and last["close"] > min(lows[-10:-1])

    # ── Volume ──
    avg_vol = sum(x["vol"] for x in c[-10:]) / 10
    high_vol = last["vol"] > avg_vol * 1.4

    # ── ICT Zone ──
    ict_zone = "No Zone"
    if ob_bull:   ict_zone = "🟢 Bullish Order Block"
    elif ob_bear: ict_zone = "🔴 Bearish Order Block"
    elif fvg_bull: ict_zone = "🟢 Bullish FVG"
    elif fvg_bear: ict_zone = "🔴 Bearish FVG"
    elif sweep_high: ict_zone = "⚡ Liquidity Sweep (Highs)"
    elif sweep_low:  ict_zone = "⚡ Liquidity Sweep (Lows)"

    # ── Session ──
    h = datetime.now(timezone.utc).hour
    if   7 <= h <= 10: session = "🇬🇧 London Killzone"
    elif 12 <= h <= 15: session = "🇺🇸 NY Killzone"
    elif 1 <= h <= 4:   session = "🌏 Asia Session"
    else:               session = "😴 Off-hours"

    # ── Signal Score ──
    score = 50
    if structure == "BULLISH": score += 15
    elif structure == "BEARISH": score -= 15
    if last["close"] > ema20: score += 8
    else: score -= 8
    if ema20 > ema50: score += 6
    else: score -= 6
    if rsi < 35: score += 12
    elif rsi > 65: score -= 12
    if ob_bull or fvg_bull: score += 10
    if ob_bear or fvg_bear: score -= 10
    if "Bullish" in pattern: score += 8
    elif "Bearish" in pattern: score -= 8
    if sweep_low: score += 7
    if sweep_high: score -= 7
    if high_vol: score += abs(score - 50) * 0.1

    # Killzone bonus
    if "Killzone" in session:
        if score > 55: score += 5
        elif score < 45: score -= 5

    # ── Final Signal ──
    if score >= 62:
        signal = "BUY"
        confidence = min(96, int(score))
    elif score <= 38:
        signal = "SELL"
        confidence = min(96, int(100 - score))
    else:
        signal = "NEUTRAL"
        confidence = int(50 + abs(score - 50))

    # ── Price Levels (ATR-based) ──
    atr = sum(
        max(c[-i]["high"] - c[-i]["low"],
            abs(c[-i]["high"] - c[-i-1]["close"]),
            abs(c[-i]["low"]  - c[-i-1]["close"]))
        for i in range(1, 15)
    ) / 14

    price = last["close"]

    if signal == "BUY":
        entry_low  = price - atr * 0.2
        entry_high = price + atr * 0.1
        sl  = price - atr * 1.2
        tp1 = price + atr * 1.0
        tp2 = price + atr * 2.0
        tp3 = price + atr * 3.5
    elif signal == "SELL":
        entry_low  = price - atr * 0.1
        entry_high = price + atr * 0.2
        sl  = price + atr * 1.2
        tp1 = price - atr * 1.0
        tp2 = price - atr * 2.0
        tp3 = price - atr * 3.5
    else:
        entry_low  = price - atr * 0.1
        entry_high = price + atr * 0.1
        sl  = price - atr * 0.8
        tp1 = price + atr * 0.8
        tp2 = price + atr * 1.5
        tp3 = price + atr * 2.5

    rr = round(atr * 2.0 / (atr * 1.2), 1)

    return {
        "signal": signal,
        "confidence": confidence,
        "price": price,
        "entry_low": entry_low,
        "entry_high": entry_high,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "rr": f"1 : {rr}",
        "rsi": round(rsi, 1),
        "ema20": round(ema20, 4),
        "ema50": round(ema50, 4),
        "structure": structure,
        "pattern": pattern,
        "ict_zone": ict_zone,
        "session": session,
        "high_vol": high_vol,
        "atr": atr,
    }

def fmt_price(symbol, price):
    if price >= 1000:  return f"{price:.2f}"
    if price >= 10:    return f"{price:.3f}"
    if price >= 1:     return f"{price:.4f}"
    if price >= 0.01:  return f"{price:.5f}"
    return f"{price:.8f}"

def format_signal(symbol, tf, data, ticker):
    p = lambda x: fmt_price(symbol, x)
    sig = data["signal"]
    conf = data["confidence"]
    chg = float(ticker.get("priceChangePercent", 0))

    sig_emoji = "🟢" if sig == "BUY" else "🔴" if sig == "SELL" else "🟡"
    trend_emoji = "📈" if data["structure"] == "BULLISH" else "📉" if data["structure"] == "BEARISH" else "↔️"

    conf_bar = "█" * (conf // 10) + "░" * (10 - conf // 10)

    msg = f"""
⚡ *CryptoSignal AI — LIVE*
━━━━━━━━━━━━━━━━━━━
{sig_emoji} *{symbol.replace('USDT','')} /USDT* `{tf}` FUTURES

💰 Price: `${p(data['price'])}` ({chg:+.2f}%)
{data['session']}

━━━━━━━━━━━━━━━━━━━
{sig_emoji} *SIGNAL: {sig}*
📊 Confidence: `{conf}%`
`{conf_bar}`

━━━━━━━━━━━━━━━━━━━
📐 *TRADE LEVELS*
┌ Entry:  `${p(data['entry_low'])} — ${p(data['entry_high'])}`
├ SL ❌:  `${p(data['sl'])}`
├ TP1 🎯: `${p(data['tp1'])}`
├ TP2 🎯: `${p(data['tp2'])}`
└ TP3 🚀: `${p(data['tp3'])}`
⚖️ R:R  `{data['rr']}`

━━━━━━━━━━━━━━━━━━━
🔍 *ICT ANALYSIS*
{trend_emoji} Structure: `{data['structure']}`
📍 Zone: `{data['ict_zone']}`
🕯 Pattern: `{data['pattern']}`
📈 RSI(14): `{data['rsi']}`
{'🔊 High Volume Confirmed' if data['high_vol'] else '🔇 Normal Volume'}

━━━━━━━━━━━━━━━━━━━
⏰ `{datetime.now().strftime('%H:%M:%S')}` UTC
⚠️ _DYOR — Not financial advice_
"""
    return msg.strip()

# ─────────────────────────────────────────
# TELEGRAM HANDLERS
# ─────────────────────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_state[uid] = {"coin": "BTCUSDT", "tf": "15m"}

    keyboard = [
        [InlineKeyboardButton("📊 Get Signal", callback_data="get_signal"),
         InlineKeyboardButton("🪙 Change Coin", callback_data="menu_coins")],
        [InlineKeyboardButton("⏱ Timeframe", callback_data="menu_tf"),
         InlineKeyboardButton("🔄 Auto Signal", callback_data="menu_auto")],
        [InlineKeyboardButton("📋 Watchlist", callback_data="watchlist")],
    ]
    await update.message.reply_text(
        "⚡ *CryptoSignal AI* — ICT Futures Scalping Bot\n\n"
        "Real-time Binance data\n"
        "ICT • Candlestick • Market Structure\n\n"
        "Select an option below:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = q.data

    if uid not in user_state:
        user_state[uid] = {"coin": "BTCUSDT", "tf": "15m"}

    state = user_state[uid]

    # ── GET SIGNAL ──
    if data == "get_signal":
        await q.edit_message_text("⏳ Analyzing market... please wait")
        try:
            symbol = state["coin"]
            tf     = state["tf"]
            klines = await get_klines(symbol, tf, 100)
            ticker = await get_ticker(symbol)
            analysis = analyze_candles(klines)
            if analysis:
                msg = format_signal(symbol, tf, analysis, ticker)
                kb = [[
                    InlineKeyboardButton("🔄 Refresh", callback_data="get_signal"),
                    InlineKeyboardButton("🪙 Change Coin", callback_data="menu_coins"),
                ],[
                    InlineKeyboardButton("⏱ Timeframe", callback_data="menu_tf"),
                    InlineKeyboardButton("🏠 Menu", callback_data="main_menu"),
                ]]
                await q.edit_message_text(msg, parse_mode=ParseMode.MARKDOWN,
                                          reply_markup=InlineKeyboardMarkup(kb))
            else:
                await q.edit_message_text("❌ Analysis failed. Try again.")
        except Exception as e:
            await q.edit_message_text(f"❌ Error: {str(e)[:100]}\n\nCheck internet connection.")

    # ── COIN MENU ──
    elif data == "menu_coins":
        coins_page1 = COINS[:15]
        coins_page2 = COINS[15:]
        page = state.get("coins_page", 1)
        coins = coins_page1 if page == 1 else coins_page2

        rows = []
        for i in range(0, len(coins), 3):
            row = [InlineKeyboardButton(
                ("✅ " if c == state["coin"] else "") + c.replace("USDT",""),
                callback_data=f"coin_{c}"
            ) for c in coins[i:i+3]]
            rows.append(row)

        nav = []
        if page == 1:
            nav.append(InlineKeyboardButton("Next ▶️", callback_data="coins_page2"))
        else:
            nav.append(InlineKeyboardButton("◀️ Prev", callback_data="coins_page1"))
        nav.append(InlineKeyboardButton("🏠 Back", callback_data="main_menu"))
        rows.append(nav)

        await q.edit_message_text(
            f"🪙 Select Coin (Page {page}/2):",
            reply_markup=InlineKeyboardMarkup(rows)
        )

    elif data == "coins_page1":
        user_state[uid]["coins_page"] = 1
        await handle_callback(update, ctx)
    elif data == "coins_page2":
        user_state[uid]["coins_page"] = 2
        user_state[uid]["coins_page"] = 2  # ensure
        q.data = "menu_coins"
        update.callback_query.data = "menu_coins"
        # manually re-render
        state["coins_page"] = 2
        coins = COINS[15:]
        rows = []
        for i in range(0, len(coins), 3):
            row = [InlineKeyboardButton(
                ("✅ " if c == state["coin"] else "") + c.replace("USDT",""),
                callback_data=f"coin_{c}"
            ) for c in coins[i:i+3]]
            rows.append(row)
        rows.append([
            InlineKeyboardButton("◀️ Prev", callback_data="coins_page1"),
            InlineKeyboardButton("🏠 Back", callback_data="main_menu")
        ])
        await q.edit_message_text("🪙 Select Coin (Page 2/2):", reply_markup=InlineKeyboardMarkup(rows))

    elif data.startswith("coin_"):
        state["coin"] = data[5:]
        await q.edit_message_text(
            f"✅ Coin set: *{state['coin'].replace('USDT','')} /USDT*\n\nNow get signal!",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📊 Get Signal", callback_data="get_signal"),
                InlineKeyboardButton("🏠 Menu", callback_data="main_menu")
            ]])
        )

    # ── TIMEFRAME MENU ──
    elif data == "menu_tf":
        rows = [[
            InlineKeyboardButton(("✅ " if state["tf"] == t else "") + t,
                                 callback_data=f"tf_{t}")
            for t in ["1m","5m","15m","30m"]
        ],[
            InlineKeyboardButton("🏠 Back", callback_data="main_menu")
        ]]
        await q.edit_message_text("⏱ Select Timeframe:",
                                  reply_markup=InlineKeyboardMarkup(rows))

    elif data.startswith("tf_"):
        state["tf"] = data[3:]
        await q.edit_message_text(
            f"✅ Timeframe: *{state['tf']}*",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📊 Get Signal", callback_data="get_signal"),
                InlineKeyboardButton("🏠 Menu", callback_data="main_menu")
            ]])
        )

    # ── AUTO MODE ──
    elif data == "menu_auto":
        is_on = uid in auto_jobs
        rows = [
            [InlineKeyboardButton("🟢 Start Auto (1 min)" , callback_data="auto_start_1"),
             InlineKeyboardButton("🟢 Start Auto (5 min)" , callback_data="auto_start_5")],
            [InlineKeyboardButton("🔴 Stop Auto Signal"   , callback_data="auto_stop")],
            [InlineKeyboardButton("🏠 Back"               , callback_data="main_menu")],
        ]
        status = "🟢 RUNNING" if is_on else "🔴 OFF"
        await q.edit_message_text(
            f"🔄 *Auto Signal Mode*\nStatus: {status}",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup(rows)
        )

    elif data.startswith("auto_start_"):
        mins = int(data.split("_")[-1])
        if uid in auto_jobs:
            auto_jobs[uid].schedule_removal()
        job = ctx.job_queue.run_repeating(
            send_auto_signal, interval=mins*60, first=5,
            data={"uid": uid, "chat_id": q.message.chat_id},
            name=str(uid)
        )
        auto_jobs[uid] = job
        await q.edit_message_text(
            f"✅ Auto signal every *{mins} minute(s)* started!\n"
            f"Coin: *{state['coin'].replace('USDT','')}* | TF: *{state['tf']}*",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔴 Stop", callback_data="auto_stop"),
                InlineKeyboardButton("🏠 Menu", callback_data="main_menu")
            ]])
        )

    elif data == "auto_stop":
        if uid in auto_jobs:
            auto_jobs[uid].schedule_removal()
            del auto_jobs[uid]
        await q.edit_message_text(
            "🔴 Auto signal stopped.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🏠 Menu", callback_data="main_menu")
            ]])
        )

    # ── WATCHLIST ──
    elif data == "watchlist":
        watchlist = ["BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","XRPUSDT"]
        await q.edit_message_text("⏳ Scanning watchlist...")
        results = []
        for sym in watchlist:
            try:
                klines = await get_klines(sym, state["tf"], 60)
                ticker = await get_ticker(sym)
                a = analyze_candles(klines)
                if a:
                    chg = float(ticker.get("priceChangePercent", 0))
                    sig_e = "🟢" if a["signal"]=="BUY" else "🔴" if a["signal"]=="SELL" else "🟡"
                    results.append(
                        f"{sig_e} *{sym.replace('USDT','')}* `{a['signal']}` "
                        f"`{a['confidence']}%` | ${fmt_price(sym, a['price'])} ({chg:+.1f}%)"
                    )
            except:
                pass

        msg = "📋 *Watchlist Scan* — " + state["tf"] + "\n━━━━━━━━━━━━━━━\n" + "\n".join(results)
        await q.edit_message_text(
            msg, parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔄 Rescan", callback_data="watchlist"),
                InlineKeyboardButton("🏠 Menu", callback_data="main_menu")
            ]])
        )

    # ── MAIN MENU ──
    elif data == "main_menu":
        keyboard = [
            [InlineKeyboardButton("📊 Get Signal", callback_data="get_signal"),
             InlineKeyboardButton("🪙 Change Coin", callback_data="menu_coins")],
            [InlineKeyboardButton("⏱ Timeframe", callback_data="menu_tf"),
             InlineKeyboardButton("🔄 Auto Signal", callback_data="menu_auto")],
            [InlineKeyboardButton("📋 Watchlist", callback_data="watchlist")],
        ]
        coin_name = state["coin"].replace("USDT","")
        await q.edit_message_text(
            f"⚡ *CryptoSignal AI*\n\n"
            f"Selected: *{coin_name}/USDT* | *{state['tf']}*\n\n"
            "Choose an option:",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

async def send_auto_signal(ctx: ContextTypes.DEFAULT_TYPE):
    job_data = ctx.job.data
    uid = job_data["uid"]
    chat_id = job_data["chat_id"]
    state = user_state.get(uid, {"coin": "BTCUSDT", "tf": "15m"})
    try:
        klines = await get_klines(state["coin"], state["tf"], 100)
        ticker = await get_ticker(state["coin"])
        analysis = analyze_candles(klines)
        if analysis:
            msg = "🤖 *AUTO SIGNAL*\n" + format_signal(state["coin"], state["tf"], analysis, ticker)
            await ctx.bot.send_message(chat_id=chat_id, text=msg, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await ctx.bot.send_message(chat_id=chat_id, text=f"⚠️ Auto signal error: {str(e)[:80]}")

async def signal_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    state = user_state.get(uid, {"coin": "BTCUSDT", "tf": "15m"})
    await update.message.reply_text("⏳ Fetching live signal...")
    try:
        klines = await get_klines(state["coin"], state["tf"], 100)
        ticker = await get_ticker(state["coin"])
        analysis = analyze_candles(klines)
        if analysis:
            msg = format_signal(state["coin"], state["tf"], analysis, ticker)
            await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        await update.message.reply_text(f"❌ Error: {e}")

# ─────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────
def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("signal", signal_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    print("✅ CryptoSignal AI Bot is running...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
