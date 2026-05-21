#!/usr/bin/env python3
import asyncio
import json
import logging
import os
import sqlite3
import sys
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from threading import Thread

from bot.config import Config
from bot.core import TradingBot
from bot.journal.logger import setup_logging

logger = logging.getLogger(__name__)

DB_PATH = Path("data/trade_journal.db")
DASHBOARD_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Trading Bot Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
*{margin:0;padding:0;box-sizing:border-box;font-family:'Segoe UI',system-ui,sans-serif}
body{background:#0f1117;color:#e1e4e8;padding:24px}
.header{display:flex;justify-content:space-between;align-items:center;margin-bottom:28px}
.header h1{font-size:24px;font-weight:600;background:linear-gradient(135deg,#58a6ff,#3fb950);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.header .badge{font-size:13px;padding:4px 14px;border-radius:20px;font-weight:500}
.badge.test{background:#1c2333;color:#58a6ff;border:1px solid #58a6ff33}
.badge.live{background:#1a2e1a;color:#3fb950;border:1px solid #3fb95033}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:16px;margin-bottom:28px}
.stat-card{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:18px}
.stat-card .label{font-size:12px;color:#8b949e;text-transform:uppercase;letter-spacing:.5px}
.stat-card .value{font-size:26px;font-weight:600;margin-top:4px}
.stat-card .value.positive{color:#3fb950}
.stat-card .value.negative{color:#f85149}
.stat-card .value.neutral{color:#e1e4e8}
.panel{background:#161b22;border:1px solid #30363d;border-radius:12px;margin-bottom:28px;overflow:hidden}
.panel h2{font-size:16px;font-weight:600;padding:16px 20px;border-bottom:1px solid #30363d;display:flex;justify-content:space-between;align-items:center}
.panel h2 .count{font-size:13px;color:#8b949e;font-weight:400}
.chart-container{padding:20px;height:300px}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;padding:12px 16px;font-size:12px;color:#8b949e;text-transform:uppercase;letter-spacing:.5px;border-bottom:1px solid #30363d;background:#0d1117}
td{padding:12px 16px;border-bottom:1px solid #21262d}
tr:hover{background:#1c2128}
.side-buy{color:#3fb950;font-weight:500}
.side-sell{color:#f85149;font-weight:500}
.pnl-pos{color:#3fb950;font-weight:500}
.pnl-neg{color:#f85149;font-weight:500}
.status-open{color:#58a6ff}
.status-closed{color:#8b949e}
.filter-bar{display:flex;gap:8px;padding:12px 20px;border-bottom:1px solid #30363d;background:#0d1117}
.filter-btn{padding:4px 14px;border-radius:16px;border:1px solid #30363d;background:transparent;color:#8b949e;cursor:pointer;font-size:13px}
.filter-btn.active{background:#1f6feb33;border-color:#1f6feb;color:#58a6ff}
.filter-btn:hover{background:#1c2128}
.footer{text-align:center;color:#484f58;font-size:13px;padding:20px;border-top:1px solid #21262d;margin-top:12px}
.charts-row{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:28px}
@media(max-width:900px){.charts-row{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body>
<div class="header">
  <div><h1>📊 Trading Bot Dashboard</h1></div>
  <div><span class="badge test" id="modeBadge">test</span></div>
</div>

<div class="stats" id="statsContainer"></div>

<div class="charts-row">
  <div class="panel"><h2>Equity Curve</h2><div class="chart-container"><canvas id="equityChart"></canvas></div></div>
  <div class="panel"><h2>PnL per Trade</h2><div class="chart-container"><canvas id="pnlChart"></canvas></div></div>
</div>

<div class="panel">
  <h2>Trades <span class="count" id="tradeCount"></span></h2>
  <div class="filter-bar">
    <button class="filter-btn active" data-filter="all">All</button>
    <button class="filter-btn" data-filter="test">Test</button>
    <button class="filter-btn" data-filter="live">Live</button>
    <button class="filter-btn" data-filter="open">Open</button>
    <button class="filter-btn" data-filter="closed">Closed</button>
  </div>
  <div style="overflow-x:auto"><table><thead><tr>
    <th>ID</th><th>Symbol</th><th>Side</th><th>Entry</th><th>Exit</th><th>Qty</th><th>PnL</th><th>Fees</th><th>Net</th><th>RR</th><th>Reason</th><th>Status</th>
  </tr></thead><tbody id="tradesBody"></tbody></table></div>
</div>

<div class="footer">Last updated: <span id="updatedAt">—</span> &middot; <a href="/health" style="color:#58a6ff">/health</a></div>

<script>
let allTrades = [], equityData = [], currentFilter = 'all';

function fmtUsd(v){const s=Math.abs(v).toFixed(2);return (v<0?'-':'')+'$'+parseFloat(s).toLocaleString()}
function fmtDate(d){try{return new Date(d).toLocaleString()}catch{return d}}

function renderStats(trades){
  const closed = trades.filter(t=>t.status==='CLOSED');
  const wins = closed.filter(t=>t.net_profit>0);
  const losses = closed.filter(t=>t.net_profit<0);
  const totalPnl = closed.reduce((s,t)=>s+(t.net_profit||0),0);
  const winRate = closed.length ? (wins.length/closed.length*100).toFixed(1) : '-';
  const avgWin = wins.length ? wins.reduce((s,t)=>s+t.net_profit,0)/wins.length : 0;
  const avgLoss = losses.length ? losses.reduce((s,t)=>s+t.net_profit,0)/losses.length : 0;
  const profitFactor = losses.length ? Math.abs(wins.reduce((s,t)=>s+t.net_profit,0) / losses.reduce((s,t)=>s+(t.net_profit||0),0)) : '-';

  document.getElementById('statsContainer').innerHTML = `
    <div class="stat-card"><div class="label">Total PnL</div><div class="value ${totalPnl>=0?'positive':'negative'}">${fmtUsd(totalPnl)}</div></div>
    <div class="stat-card"><div class="label">Win Rate</div><div class="value neutral">${winRate}%</div></div>
    <div class="stat-card"><div class="label">Total Trades</div><div class="value neutral">${closed.length}</div></div>
    <div class="stat-card"><div class="label">Open Positions</div><div class="value neutral">${trades.filter(t=>t.status==='OPEN').length}</div></div>
    <div class="stat-card"><div class="label">Avg Win</div><div class="value positive">${fmtUsd(avgWin)}</div></div>
    <div class="stat-card"><div class="label">Avg Loss</div><div class="value negative">${fmtUsd(avgLoss)}</div></div>
    <div class="stat-card"><div class="label">Profit Factor</div><div class="value neutral">${typeof profitFactor==='number'?profitFactor.toFixed(2):profitFactor}</div></div>
    <div class="stat-card"><div class="label">Best Trade</div><div class="value positive">${closed.length?fmtUsd(Math.max(...closed.map(t=>t.net_profit||0))):'-'}</div></div>
  `;
}

function renderTable(trades){
  const filtered = currentFilter==='all' ? trades :
    currentFilter==='test' ? trades.filter(t=>t.is_test) :
    currentFilter==='live' ? trades.filter(t=>!t.is_test) :
    currentFilter==='open' ? trades.filter(t=>t.status==='OPEN') :
    trades.filter(t=>t.status==='CLOSED');
  document.getElementById('tradeCount').textContent = `(${filtered.length})`;
  document.getElementById('tradesBody').innerHTML = filtered.map(t=>`
    <tr>
      <td>${t.id}</td>
      <td>${t.symbol}</td>
      <td class="side-${t.side.toLowerCase()}">${t.side.toUpperCase()}</td>
      <td>${fmtUsd(t.entry_price)}</td>
      <td>${t.exit_price?fmtUsd(t.exit_price):'-'}</td>
      <td>${parseFloat(t.quantity).toFixed(t.symbol.startsWith('XAU')?2:4)}</td>
      <td class="${(t.gross_profit||0)>=0?'pnl-pos':'pnl-neg'}">${t.gross_profit?fmtUsd(t.gross_profit):'-'}</td>
      <td>${t.fees?fmtUsd(t.fees):'-'}</td>
      <td class="${(t.net_profit||0)>=0?'pnl-pos':'pnl-neg'}">${t.net_profit?fmtUsd(t.net_profit):'-'}</td>
      <td>${t.rr_ratio?t.rr_ratio.toFixed(2):'-'}</td>
      <td style="color:#8b949e;font-size:13px">${t.exit_reason||'-'}</td>
      <td class="status-${t.status.toLowerCase()}">${t.status}${t.is_test?' (test)':''}</td>
    </tr>
  `).join('');
}

function renderCharts(){
  const eqCtx = document.getElementById('equityChart').getContext('2d');
  const labels = equityData.map((_,i)=>i);
  const vals = equityData.map(d=>d.trading_balance);
  new Chart(eqCtx, {
    type:'line', data:{
      labels: labels.map(i=>i===0?'Start':i===labels.length-1?'Now':''),
      datasets:[{
        label:'Balance', data:vals, borderColor:'#58a6ff',
        backgroundColor:'rgba(88,166,255,0.08)', fill:true,
        tension:0.3, pointRadius:0, borderWidth:2
      }]
    },
    options:{
      responsive:true, maintainAspectRatio:false,
      plugins:{legend:{display:false}},
      scales:{
        x:{grid:{color:'#21262d'},ticks:{color:'#8b949e',maxRotation:0}},
        y:{grid:{color:'#21262d'},ticks:{color:'#8b949e',callback:v=>'$'+v.toLocaleString()}}
      }
    }
  });

  const pnlCtx = document.getElementById('pnlChart').getContext('2d');
  const closed = allTrades.filter(t=>t.status==='CLOSED'&&t.net_profit!==null);
  new Chart(pnlCtx, {
    type:'bar', data:{
      labels: closed.map(t=>'#'+t.id),
      datasets:[{
        label:'PnL', data:closed.map(t=>t.net_profit||0),
        backgroundColor:closed.map(t=>(t.net_profit||0)>=0?'rgba(63,185,80,0.7)':'rgba(248,81,73,0.7)'),
        borderColor:closed.map(t=>(t.net_profit||0)>=0?'#3fb950':'#f85149'),
        borderWidth:1
      }]
    },
    options:{
      responsive:true, maintainAspectRatio:false,
      plugins:{legend:{display:false}},
      scales:{
        x:{grid:{color:'#21262d'},ticks:{color:'#8b949e'}},
        y:{grid:{color:'#21262d'},ticks:{color:'#8b949e',callback:v=>'$'+v.toLocaleString()}}
      }
    }
  });
}

async function refresh(){
  try{
    const [tradesRes, equityRes, modeRes] = await Promise.all([
      fetch('/api/trades'), fetch('/api/equity'), fetch('/api/mode')
    ]);
    allTrades = await tradesRes.json();
    equityData = await equityRes.json();
    const mode = await modeRes.json();
    document.getElementById('modeBadge').textContent = mode.mode;
    document.getElementById('modeBadge').className = 'badge ' + (mode.mode==='test'?'test':'live');
    renderStats(allTrades);
    renderTable(allTrades);
    if(window.eqChart) window.eqChart.destroy();
    if(window.pnlChart) window.pnlChart.destroy();
    renderCharts();
    document.getElementById('updatedAt').textContent = new Date().toLocaleString();
  }catch(e){console.error('Refresh error:',e)}
}

document.querySelectorAll('.filter-btn').forEach(btn=>{
  btn.addEventListener('click',()=>{
    document.querySelectorAll('.filter-btn').forEach(b=>b.classList.remove('active'));
    btn.classList.add('active');
    currentFilter = btn.dataset.filter;
    renderTable(allTrades);
  });
});

refresh();
setInterval(refresh,15000);
</script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/":
            self._send_html(200, DASHBOARD_HTML)
        elif path == "/health":
            self._send_json({"status": "alive"})
        elif path == "/api/mode":
            test_mode = os.getenv("TEST_MODE", "true") == "true"
            self._send_json({"mode": "test" if test_mode else "live"})
        elif path == "/api/trades":
            self._send_json(self._query_db("""
                SELECT * FROM trades ORDER BY entry_time DESC LIMIT 200
            """))
        elif path == "/api/equity":
            self._send_json(self._query_db("""
                SELECT timestamp, trading_balance, vault_balance,
                       daily_drawdown_pct, total_drawdown_pct, open_positions
                FROM equity_snapshots ORDER BY id ASC
            """))
        elif path == "/api/stats":
            self._send_json(self._compute_stats())
        else:
            self._send_json({"error": "not found"}, 404)

    def _query_db(self, sql: str, params=()) -> list:
        if not DB_PATH.exists():
            return []
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
            conn.close()
            return [dict(r) for r in rows]
        except Exception as e:
            return [{"error": str(e)}]

    def _compute_stats(self) -> dict:
        rows = self._query_db("SELECT * FROM trades")
        closed = [r for r in rows if r.get("status") == "CLOSED"]
        wins = [r for r in closed if (r.get("net_profit") or 0) > 0]
        losses = [r for r in closed if (r.get("net_profit") or 0) < 0]
        return {
            "total_trades": len(closed),
            "open_positions": len([r for r in rows if r.get("status") == "OPEN"]),
            "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0,
            "total_pnl": round(sum(r.get("net_profit") or 0 for r in closed), 2),
            "avg_win": round(sum(r.get("net_profit") or 0 for r in wins) / len(wins), 2) if wins else 0,
            "avg_loss": round(sum(r.get("net_profit") or 0 for r in losses) / len(losses), 2) if losses else 0,
        }

    def _send_html(self, code: int, html: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def _send_json(self, data, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data, default=str).encode())

    def log_message(self, format, *args):
        pass


def run_dashboard_server(port: int = 8080) -> None:
    try:
        server = HTTPServer(("0.0.0.0", port), DashboardHandler)
    except OSError as e:
        logger.error("Dashboard server failed to bind port %d: %s", port, e)
        return
    logger.info("Dashboard server listening on http://0.0.0.0:%d", port)
    server.serve_forever()


async def async_main() -> None:
    config = Config()
    setup_logging(config)

    dash_port = int(os.getenv("DASHBOARD_PORT", "8080"))
    dash_thread = Thread(target=run_dashboard_server, args=(dash_port,), daemon=True)
    dash_thread.start()

    os.environ["TEST_MODE"] = str(config.is_test_mode).lower()

    logger.info("Starting Bybit V5 Trading Bot")
    logger.info("Lot sizing mode: %s", config.lot_sizing_mode)
    logger.info("Default asset: %s", config.default_asset)
    logger.info("Testnet: %s  Test mode: %s", config.is_testnet, config.is_test_mode)

    bot = TradingBot(config)
    await bot.run()


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        logger.info("Received keyboard interrupt")
    except Exception as e:
        logger.critical("Unhandled exception: %s", e, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
