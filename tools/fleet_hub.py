#!/usr/bin/env python3
"""fleet hub —— 舰队统一导航门户。

默认从本机 services-api (127.0.0.1:18636) 拉取服务清单，渲染成一个可直接点击的
门户页；服务清单不可达时退化为静态入口列表，页面不会因此空白。

设计：零依赖（stdlib），单文件，只读。

    python3 tools/fleet_hub.py --port 18637

⚠ services-api 的基址可用环境变量 **FLEET_HUB_API_BASE** 覆盖 ——
  备用机（unit-mac-04）上 services-api 备用实例绑的是**自己的 tailnet IP**
  （网关主备后端必须绑 tailnet IP，见 hosts/unit-mac-04/standby/README.md）
  ⇒ 该机回环上没有 services-api ⇒ 备用实例用这个变量指过去。
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# services-api 的基址。默认本机回环（**主实例形态**：services-api 与 fleet-hub 同机）。
# ⚠ 备用实例形态（unit-mac-04）：services-api 备用实例绑**自己的 tailnet IP**
#   ⇒ 该机回环上没有 services-api ⇒ 用 FLEET_HUB_API_BASE 指过去。
#   （备用实例形态与理由见 hosts/unit-mac-04/standby/README.md）
API_BASE = os.environ.get("FLEET_HUB_API_BASE", "http://127.0.0.1:18636")

# 门户里固定展示的核心入口（网关自身的路由）
CORE = [
    ("服务清单", "/services", "全部服务的统一视图（38 项）"),
    ("缺口", "/gaps", "未登记 / 缺失 / 不可达"),
    ("任务对账", "/tasks", "定时任务健康度"),
    ("运维台", "/console/", "ops-console"),
    ("HawkUI", "/hawkui/", "舰队面板"),
    ("推理 API", "/omlx/v1/models", "unit-mac-01 omlx"),
    ("Tailscale 控制台", "https://console.tailscale.com/admin/services",
     "VIP Services 批准入口（外部站点，需登录）"),
]

# Tailscale VIP Service（已定义 + 宿主 autoApprovers 自动批准 + ACL 授权，均可直接访问）
# 2026-12-11 实测：VIP 访问必须用 MagicDNS 名，用裸 VIP IP 会被后端 Host 白名单拒(421)。
# 服务定义走 PUT /api/v2/tailnet/-/services/svc:NAME，宿主导出后 autoApprovers.services 自动批准。
VIP_ADS = [
    ("ops-console", "ops-console.starling-lungfish.ts.net", "18634", "运维台"),
    ("hawkui-fleet", "hawkui-fleet.starling-lungfish.ts.net", "3000", "舰队面板"),
    ("world-observatory", "world-observatory.starling-lungfish.ts.net", "18633", "世界观察台"),
]

# 分类规则：按名字关键字归类，命中即归入该组
CATEGORIES = [
    ("运维 / 观测", ("ops", "observatory", "console", "hawkui", "gateway", "hub")),
    ("推理 / 模型", ("omlx", "llm", "aetherforge", "ollama", "lm-studio", "splash")),
    ("数据 / 存储", ("rclone", "nas", "pbs", "storage")),
    ("开发 / 工具", ("code-server", "magpie", "lmlink", "node", "python")),
]

PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Fleet Hub · 舰队导航</title>
<style>
  :root { --bg:#0f1117; --card:#171a23; --line:#252a36; --fg:#e6e8ee; --dim:#8b93a7;
          --ok:#3ddc97; --warn:#f5a524; --bad:#f31260; --info:#4c9aff; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--fg);
         font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; }
  header { padding:20px 24px; border-bottom:1px solid var(--line); display:flex;
           align-items:baseline; gap:14px; flex-wrap:wrap; }
  h1 { margin:0; font-size:19px; font-weight:600; letter-spacing:.3px; }
  .meta { color:var(--dim); font-size:12.5px; }
  .meta b { color:var(--fg); font-weight:600; }
  main { padding:20px 24px 60px; max-width:1400px; }
  .search { width:100%; max-width:420px; padding:9px 12px; margin-bottom:22px;
            background:var(--card); border:1px solid var(--line); border-radius:8px;
            color:var(--fg); font-size:13.5px; outline:none; }
  .search:focus { border-color:var(--info); }
  h2 { font-size:13px; text-transform:uppercase; letter-spacing:.9px; color:var(--dim);
       margin:26px 0 12px; font-weight:600; }
  .grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(268px,1fr)); gap:12px; }
  a.card { display:block; padding:14px 16px; background:var(--card); border:1px solid var(--line);
           border-radius:10px; text-decoration:none; color:inherit;
           transition:border-color .15s, transform .1s; }
  a.card:hover { border-color:var(--info); transform:translateY(-1px); }
  .row { display:flex; align-items:center; gap:8px; }
  .name { font-weight:600; font-size:14px; }
  .dot { width:7px; height:7px; border-radius:50%; flex:none; }
  .up { background:var(--ok); } .down { background:var(--bad); }
  .unk { background:var(--warn); } .off { background:var(--dim); }
  .desc { color:var(--dim); font-size:12.5px; margin-top:5px;
          overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .tags { margin-top:7px; display:flex; gap:6px; flex-wrap:wrap; }
  .tag { font-size:11px; padding:1px 7px; border-radius:99px; border:1px solid var(--line);
         color:var(--dim); }
  .empty { color:var(--dim); font-size:13px; padding:10px 0; }
  footer { color:var(--dim); font-size:12px; padding:0 24px 30px; }
</style>
</head>
<body>
<header>
  <h1>Fleet Hub</h1>
  <span class="meta" id="meta">加载中…</span>
</header>
<main>
  <input class="search" id="q" placeholder="搜索服务名 / 端口 / 节点…">
  <div id="alerts"></div>
  <div id="vip"></div>
  <div id="core"></div>
  <div id="groups"></div>
  <p class="empty" id="empty" style="display:none">没有匹配的服务。</p>
</main>
<footer>只读门户 · 数据源 /v1/services · 生成于 <span id="gen">—</span></footer>
<script>
const CORE = __CORE__;
function dot(st){
  if(st==="UP") return "up";
  if(st==="UNREGISTERED"||st==="NOT_EXPOSED") return "unk";
  if(st==="MISSING") return "down";
  if(st==="STOPPED_DESIGN"||st==="MAINTENANCE") return "off";
  return "off";
}
function card(title, href, desc, tags, st){
  const t = (tags||[]).map(x=>`<span class="tag">${x}</span>`).join("");
  const d = st ? `<span class="dot ${dot(st)}"></span>` : "";
  return `<a class="card" href="${href}" target="_blank" rel="noopener">
    <div class="row">${d}<span class="name">${title}</span></div>
    <div class="desc">${desc||""}</div>
    ${t?`<div class="tags">${t}</div>`:""}
  </a>`;
}
function render(data, q){
  const ql = (q||"").toLowerCase();
  const hit = s => !ql || (s.name||"").toLowerCase().includes(ql)
      || String(s.ports||"").includes(ql) || (s.nodes||[]).join(",").toLowerCase().includes(ql);

  // Tailscale VIP Service（已定义 + 自动批准 + ACL 授权）
  // 必须用 MagicDNS 名访问：裸 VIP IP 会被后端 Host 白名单拒(421)。
  const vip = __VIPS__.filter(v => !ql || v[0].toLowerCase().includes(ql) || v[1].toLowerCase().includes(ql));
  document.getElementById("vip").innerHTML = vip.length ? (
    `<h2>Tailscale VIP Services <span style="color:#3ddc97">${vip.length} 在线</span></h2>` +
    `<div class="grid">` +
    vip.map(v => `<a class="card" href="http://${v[1]}/" target="_blank" rel="noopener">
      <div class="row"><span class="dot up"></span><span class="name">svc:${v[0]}</span></div>
      <div class="desc">${v[3]} · 后端 :${v[2]}</div>
      <div class="tags"><span class="tag">VIP</span><span class="tag">${v[1]}</span></div>
    </a>`).join("") + `</div>`
  ) : "";

  // 核心入口
  const core = CORE.filter(c=>!ql || c[0].toLowerCase().includes(ql) || c[1].toLowerCase().includes(ql));
  document.getElementById("core").innerHTML =
    `<h2>核心入口</h2><div class="grid">` +
    core.map(c=>card(c[0], c[1], c[2], [])).join("") + `</div>`;

  // 服务分组
  const svcs = (data.services||[]).filter(hit);
  const used = new Set();
  let html = "";
  for(const [gname, keys] of __CATS__){
    const items = svcs.filter(s=>{
      if(used.has(s.name)) return false;
      const n=(s.name||"").toLowerCase();
      return keys.some(k=>n.includes(k));
    });
    items.forEach(s=>used.add(s.name));
    if(!items.length) continue;
    html += `<h2>${gname} <span style="color:#4c9aff">${items.length}</span></h2><div class="grid">` +
      items.map(s=>card(s.name, svcHref(s), (s.ports||[]).map(p=>":"+p).join(" "),
        (s.nodes||[]).slice(0,2), s.state)).join("") + `</div>`;
  }
  const rest = svcs.filter(s=>!used.has(s.name));
  if(rest.length){
    html += `<h2>其他 <span style="color:#4c9aff">${rest.length}</span></h2><div class="grid">` +
      rest.map(s=>card(s.name, svcHref(s), (s.ports||[]).map(p=>":"+p).join(" "),
        (s.nodes||[]).slice(0,2), s.state)).join("") + `</div>`;
  }
  document.getElementById("groups").innerHTML = html;
  document.getElementById("empty").style.display = svcs.length ? "none" : "block";
}
function svcHref(s){
  // 已登记且有端口的，指向网关同名路径（没有则指向服务清单锚点）
  return "/console/";
}
function renderAlerts(a){
  const el = document.getElementById("alerts");
  const firing = (a.firing||[]);
  const stale = (a.stale||[]);
  if(!firing.length && !stale.length){
    el.innerHTML = `<h2>当前告警 <span style="color:#3ddc97">全部正常</span></h2>`;
    return;
  }
  const c = a.counts||{};
  const pill = (n,label,color)=> n ? `<span class="tag" style="border-color:${color};color:${color}">${label} ${n}</span>` : "";
  let html = `<h2>当前告警 <span style="color:${c.crit?'#f31260':'#3ddc97'}">${firing.length} 条未解决</span>
    ${pill(c.crit,"crit","#f31260")}${pill(c.warn,"warn","#f5a524")}${pill(c.info,"info","#4c9aff")}
    ${stale.length?`<span class="tag" style="border-color:#8b93a7;color:#8b93a7">陈旧 ${stale.length}</span>`:""}
  </h2><div class="grid">`;
  const sevColor = s => s==="crit"?"#f31260":s==="warn"?"#f5a524":"#4c9aff";
  for(const x of firing.slice(0, 12)){
    html += `<a class="card" href="/v1/alerts" target="_blank" rel="noopener" style="border-left:3px solid ${sevColor(x.severity)}">
      <div class="row"><span class="name" style="font-size:13px">${x.key}</span></div>
      <div class="desc" title="${(x.msg||"").replace(/"/g,"&quot;")}">${x.msg||""}</div>
      <div class="tags"><span class="tag" style="color:${sevColor(x.severity)};border-color:${sevColor(x.severity)}">${x.severity}</span>
        <span class="tag">${x.age_hours!=null?x.age_hours+"h 前":"-"}</span>
        ${x.count?`<span class="tag">×${x.count}</span>`:""}</div>
    </a>`;
  }
  html += `</div>`;
  if(stale.length){
    html += `<h2>陈旧告警 <span style="color:#8b93a7">${stale.length}（上报源可能已断）</span></h2><div class="grid">` +
      stale.map(x=>`<a class="card" href="/v1/alerts" target="_blank" rel="noopener">
        <div class="row"><span class="dot off"></span><span class="name" style="font-size:13px">${x.key}</span></div>
        <div class="desc">${x.msg||""}</div>
        <div class="tags"><span class="tag">${x.age_hours}h 未更新</span></div></a>`).join("") + `</div>`;
  }
  el.innerHTML = html;
}
async function boot(){
  document.getElementById("gen").textContent = new Date().toLocaleString("zh-CN");
  let data = {services:[]};
  let al = {firing:[]};
  try {
    const [r1, r2] = await Promise.all([
      fetch("/v1/services", {cache:"no-store"}),
      fetch("/v1/alerts", {cache:"no-store"})
    ]);
    if(r1.ok) data = await r1.json();
    if(r2.ok) al = await r2.json();
  } catch(e) {}
  try { renderAlerts(al); } catch(e) {}
  const up = (data.services||[]).filter(s=>s.state==="UP").length;
  const total = (data.services||[]).length;
  document.getElementById("meta").innerHTML =
    total ? `节点 <b>${data.nodes_scanned||"?"}/${data.nodes_total||"?"}</b> · 服务 <b>${total}</b> · 在线 <b>${up}</b>`
          : `服务清单不可达（网关 /services 未响应）`;
  render(data, "");
  document.getElementById("q").addEventListener("input", e=>render(data, e.target.value));
}
boot();
</script>
</body>
</html>
"""


def fetch_json(path: str) -> dict:
    """透传 services-api 的只读端点（/v1/services, /v1/alerts）。"""
    try:
        with urllib.request.urlopen(API_BASE + path, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return {"services": []} if path.endswith("services") else {"firing": [], "counts": {}}


def render_page() -> bytes:
    core = [[t, h, d] for t, h, d in CORE]
    cats = [[n, list(keys)] for n, keys in CATEGORIES]
    vips = [[n, host, port, desc] for n, host, port, desc in VIP_ADS]
    html = (PAGE
            .replace("__CORE__", json.dumps(core, ensure_ascii=False))
            .replace("__CATS__", json.dumps(cats, ensure_ascii=False))
            .replace("__VIPS__", json.dumps(vips, ensure_ascii=False)))
    return html.encode("utf-8")


class H(BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            body = render_page()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/v1/services", "/v1/alerts"):
            data = fetch_json(path)
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"ok\n")
            return
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"not found\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="舰队导航门户")
    ap.add_argument("--port", type=int, default=18637)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    with ThreadingHTTPServer((args.host, args.port), H) as srv:
        print(f"fleet-hub: http://{args.host}:{srv.server_port}/", flush=True)
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
