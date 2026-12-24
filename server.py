#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企业微信本地数据 MCP 服务（可打包为单个 exe）。

核心职责：
  1. 后台服务定期（默认 60 秒，可配）把「Key + 目录」对应的最新聊天增量同步进本地 SQLite 缓存库。
  2. 提供内置网页控制台（填写 Key 和目录、查看同步状态、一键复制 MCP JSON 配置）。
  3. 对外提供 MCP 接口（Streamable HTTP 与 stdio 双模式），MCP 工具只读本地缓存库。

Key 解析与提取由独立工具 WeComKeyExtractor 负责。
"""
import argparse
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp_tools import ToolRegistry

VERSION = '1.0.0'

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>企业微信本地数据 MCP 服务</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; background:#f4f6fa; color:#1f2937; }
  header { background:#1e293b; color:#fff; padding:18px 28px; }
  header h1 { font-size:19px; margin:0; }
  header p { font-size:12px; color:#94a3b8; margin:6px 0 0; }
  .container { max-width:1060px; margin:24px auto; padding:0 20px; display:grid; gap:20px; }
  .card { background:#fff; border:1px solid #e5e7eb; border-radius:10px; padding:20px 24px; }
  .card h2 { margin:0 0 14px; font-size:16px; }
  label { display:block; font-size:13px; color:#374151; margin-bottom:6px; font-weight:500; }
  input[type=text], input[type=number] { width:100%; padding:9px 11px; border:1px solid #d1d5db; border-radius:6px; font-size:14px; }
  .row2 { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:12px; }
  button { cursor:pointer; border:none; border-radius:6px; padding:9px 14px; font-size:13px; background:#2563eb; color:#fff; }
  button.secondary { background:#e5e7eb; color:#374151; }
  button.warn { background:#d97706; }
  button.danger { background:#ef4444; }
  button:disabled { background:#9ca3af; cursor:not-allowed; }
  .hint { font-size:12px; color:#6b7280; margin-top:5px; line-height:1.5; }
  .mcp-box { background:#0f172a; color:#e2e8f0; border-radius:8px; padding:14px 16px; font-family:ui-monospace,Menlo,monospace; font-size:12.5px; white-space:pre-wrap; word-break:break-all; margin-bottom:8px; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:10px 8px; border-bottom:1px solid #e5e7eb; vertical-align:middle; }
  th { font-size:12px; color:#6b7280; background:#f9fafb; }
  .ops button { padding:5px 9px; font-size:12px; margin-right:4px; }
  #toast { position:fixed; top:20px; right:20px; background:#1e293b; color:#fff; padding:12px 18px; border-radius:8px; font-size:13px; display:none; z-index:999; }
  #logbox { background:#f8fafc; border:1px solid #e5e7eb; padding:10px 12px; border-radius:6px; font-family:monospace; font-size:12px; max-height:130px; overflow:auto; white-space:pre-wrap; }
</style>
</head>
<body>
<header>
  <h1>企业微信本地数据 MCP 服务</h1>
  <p>本服务负责：定时把源数据增量同步进本地 SQLite 缓存库 ｜ MCP 接口只读缓存库 ｜ 找 Key 请使用独立的 Key 提取器</p>
</header>
<div class="container">

  <div class="card">
    <h2>1. 填写 Key 与数据目录（添加后首次自动全量同步）</h2>
    <div class="row2">
      <div><label>名称（自定义备注）</label><input type="text" id="name" placeholder="如：电脑企微 / 手机数据包"></div>
      <div><label>数据库密钥 Key（32 位 hex，由独立 Key 提取器获得）</label><input type="text" id="key_hex" placeholder="粘贴 Key 提取器算出的 32 位密钥" style="font-family:monospace"></div>
    </div>
    <div style="margin-bottom:12px">
      <label>企业微信数据目录（含 Messages1/Info.db 的目录绝对路径）</label>
      <div style="display:flex;gap:8px">
        <input type="text" id="data_dir" placeholder="Windows: C:\Users\xxx\Documents\WXWork\123456\Data 或 Mac: /Users/xxx/.../Profiles/<ID>">
        <button type="button" class="secondary" onclick="browseDir()">选择目录…</button>
      </div>
      <div class="hint">首次添加会自动验证 Key 并全量同步一次；之后后台每 <b id="intervalLabel">60</b> 秒自动增量拉取新消息，也可手动点「立即增量同步」。原始企微文件只读不改。</div>
    </div>
    <button id="addBtn" onclick="addDs()">添加并立即同步</button>
    <div style="margin-top:14px;display:flex;align-items:center;gap:10px">
      <label style="margin:0">后台自动增量间隔（秒）：</label>
      <input type="number" id="autoSec" value="60" min="10" style="width:100px">
      <button class="secondary" onclick="saveCfg()">保存间隔</button>
    </div>
    <div id="logbox" style="margin-top:12px">就绪。</div>
  </div>

  <div class="card">
    <h2>2. 已配置的数据集（MCP 工具只读这里的本地缓存库）</h2>
    <table>
      <thead><tr><th>ID</th><th>名称</th><th>目录</th><th>Key</th><th>缓存消息数</th><th>最后同步时间</th><th>操作</th></tr></thead>
      <tbody id="dsBody"></tbody>
    </table>
  </div>

  <div class="card">
    <h2>3. 复制 MCP 配置到 Agent</h2>
    <label>方式 A：HTTP 方式接入（推荐，只要本服务开着就能连）</label>
    <div class="mcp-box" id="mcpHttp"></div>
    <button onclick="copyBox('mcpHttp')">一键复制 HTTP MCP 配置</button>

    <label style="margin-top:16px">方式 B：stdio 方式接入（Agent 直接拉起本程序，读取下面目录中的配置）</label>
    <div class="mcp-box" id="mcpStdio"></div>
    <button class="secondary" onclick="copyBox('mcpStdio')">一键复制 stdio MCP 配置</button>
  </div>
</div>
<div id="toast"></div>
<script>
const PORT = __PORT__;
document.getElementById('mcpHttp').textContent = JSON.stringify({mcpServers:{"wecom-local-data":{type:"streamable-http", url:"http://127.0.0.1:"+PORT+"/mcp"}}}, null, 2);
document.getElementById('mcpStdio').textContent = JSON.stringify({mcpServers:{"wecom-local-data":{command:"__EXE_PATH__", args:["--stdio"]}}}, null, 2);

function toast(msg) {
  const t = document.getElementById('toast'); t.textContent = msg; t.style.display = 'block';
  setTimeout(() => t.style.display = 'none', 3500);
}
function log(msg) {
  const b = document.getElementById('logbox');
  b.textContent += '\n' + new Date().toLocaleTimeString() + ' ' + msg;
  b.scrollTop = b.scrollHeight;
}
function copyBox(id) {
  navigator.clipboard.writeText(document.getElementById(id).textContent);
  toast('MCP 配置已复制，粘贴到 Agent 的 MCP 配置文件中即可');
}
async function api(path, body) {
  const r = await fetch(path, {method: body ? 'POST' : 'GET', headers:{'Content-Type':'application/json'}, body: body ? JSON.stringify(body) : undefined});
  const j = await r.json();
  if (j.error) throw new Error(j.error);
  return j;
}
async function refresh() {
  try {
    const j = await api('/api/datasets');
    if (j.auto_interval) { document.getElementById('autoSec').value = j.auto_interval; document.getElementById('intervalLabel').textContent = j.auto_interval; }
    const body = document.getElementById('dsBody'); body.innerHTML = '';
    (j.datasets || []).forEach(d => {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td>${d.id}</td><td><b>${d.name}</b></td>
        <td style="max-width:220px;word-break:break-all;font-size:12px">${d.data_dir}</td>
        <td style="font-family:monospace;font-size:12px">${d.key_masked}</td>
        <td>${d.message_count}</td>
        <td style="font-size:12px">${d.last_sync_at || '-'}</td>
        <td class="ops">
          <button onclick="syncDs(${d.id}, false, this)">立即增量同步</button>
          <button class="warn" onclick="syncDs(${d.id}, true, this)">全量重建</button>
          <button class="danger" onclick="delDs(${d.id})">删除</button>
        </td>`;
      body.appendChild(tr);
    });
  } catch(e) {}
}
async function addDs() {
  const name = document.getElementById('name').value.trim();
  const key_hex = document.getElementById('key_hex').value.trim();
  const data_dir = document.getElementById('data_dir').value.trim();
  if (!key_hex || !data_dir) { toast('请填写 Key 和数据目录'); return; }
  const btn = document.getElementById('addBtn'); btn.disabled = true;
  try {
    log('校验 Key 并同步…');
    const j = await api('/api/datasets', {name, key_hex, data_dir, auto_sync: true});
    log('首次全量同步完成: ' + JSON.stringify(j.sync_result));
    toast('添加并首次同步成功！');
    document.getElementById('name').value = ''; document.getElementById('key_hex').value = '';
    refresh();
  } catch(e) { log('失败: ' + e.message); toast(e.message); }
  finally { btn.disabled = false; }
}
async function syncDs(id, full, btn) {
  btn.disabled = true;
  try {
    const s = await api('/api/sync', {id, full});
    log(`数据集 #${id} ${full?'全量重建':'增量同步'}完成：新增 ${s.added_messages} 条，累计 ${s.total_messages} 条`);
    toast('同步完成：新增 ' + s.added_messages + ' 条');
  } catch(e) { log('同步失败: ' + e.message); toast(e.message); }
  finally { btn.disabled = false; refresh(); }
}
async function delDs(id) {
  if (!confirm('删除此数据集及其本地缓存库？（不影响企微原文件）')) return;
  await api('/api/delete', {id}); refresh();
}
async function browseDir() {
  try {
    const j = await api('/api/browse-dir', {});
    if (j.path) document.getElementById('data_dir').value = j.path;
  } catch(e) { toast('选择目录失败: ' + e.message + '，请手动粘贴绝对路径'); }
}
async function saveCfg() {
  const sec = parseInt(document.getElementById('autoSec').value || '60');
  await api('/api/config', {auto_interval: Math.max(10, sec)});
  document.getElementById('intervalLabel').textContent = Math.max(10, sec);
  toast('已保存自动增量间隔');
}
refresh();
setInterval(refresh, 8000);
</script>
</body>
</html>
"""


class McpProtocol:
    def __init__(self, registry: ToolRegistry):
        self.reg = registry

    def handle(self, req):
        if not isinstance(req, dict):
            return None
        method = req.get('method', '')
        mid = req.get('id')
        is_notif = 'id' not in req or mid is None
        if method == 'initialize':
            result = {
                "protocolVersion": req.get('params', {}).get('protocolVersion', '2025-03-26'),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "wecom-local-mcp-service", "version": VERSION},
            }
        elif method == 'ping':
            result = {}
        elif method == 'tools/list':
            result = {"tools": self.reg.list_tools()}
        elif method == 'tools/call':
            p = req.get('params', {})
            result = self.reg.call_tool(p.get('name', ''), p.get('arguments', {}))
        elif method.startswith('notifications/') or method == 'initialized':
            return None
        else:
            if is_notif:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        if is_notif:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": result}


def run_service(store_dir: str, port: int, open_browser=True):
    store_dir = os.path.abspath(store_dir)
    os.makedirs(store_dir, exist_ok=True)
    registry = ToolRegistry(store_dir)
    cfg_file = os.path.join(store_dir, 'service_settings.json')
    state = {'auto_interval': 60, 'stop': False}
    if os.path.exists(cfg_file):
        try:
            state['auto_interval'] = max(10, int(json.loads(Path(cfg_file).read_text()).get('auto_interval', 60)))
        except Exception:
            pass

    sync_lock = threading.Lock()

    def bg_worker():
        while not state['stop']:
            # 等待到下一轮
            for _ in range(int(state['auto_interval'] * 2)):
                if state['stop']:
                    return
                time.sleep(0.5)
            # 对所有已有数据集执行增量同步（首次添加时已立即同步）
            try:
                with sync_lock:
                    for d in registry.store.list_datasets():
                        if d.get('last_sync_at'):
                            registry.store.sync_dataset(d['id'], full=False)
            except Exception as e:
                sys.stderr.write(f"[bg-sync] 增量同步提示: {e}\n")

    t = threading.Thread(target=bg_worker, daemon=True)
    t.start()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            pass  # 保持控制台清爽

        def _send_json(self, obj, status=200, extra=None):
            body = b'' if obj is None else json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, Mcp-Session-Id, mcp-protocol-version')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, DELETE, OPTIONS')
            if extra:
                for k, v in extra.items():
                    self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_OPTIONS(self):
            self._send_json(None, 204)

        def do_GET(self):
            if self.path == '/' or self.path.startswith('/?'):
                html = (HTML_PAGE.replace('__PORT__', str(port))
                        .replace('__EXE_PATH__', os.path.abspath(sys.argv[0]).replace('\\', '/'))).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif self.path == '/api/datasets':
                self._send_json({'datasets': registry.store.list_datasets(), 'auto_interval': state['auto_interval']})
            elif self.path.startswith('/mcp'):
                # Streamable HTTP 标准：无 SSE 流需求时返回 405
                self._send_json({'jsonrpc': '2.0', 'error': {'code': -32000, 'message': 'Use POST for JSON-RPC messages'}, 'id': None}, 405)
            else:
                self._send_json({'error': 'not found'}, 404)

        def do_DELETE(self):
            self._send_json(None, 200)

        def do_POST(self):
            try:
                ln = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(ln).decode('utf-8')) if ln else {}
            except Exception as e:
                self._send_json({'error': f'Invalid JSON: {e}'}, 400)
                return

            if self.path.startswith('/mcp'):
                if isinstance(body, list):
                    rs = [r for r in (McpProtocol(registry).handle(x) for x in body) if r is not None]
                    self._send_json(rs if rs else None, 200 if rs else 202)
                else:
                    r = McpProtocol(registry).handle(body)
                    self._send_json(r if r is not None else None, 200 if r is not None else 202,
                                    {'Mcp-Session-Id': 'wecom-local-session'})
            elif self.path == '/api/datasets':
                try:
                    pid = registry.store.add_dataset(body.get('name', ''), body.get('data_dir', ''), body.get('key_hex', ''))
                    sr = None
                    if body.get('auto_sync', True):
                        with sync_lock:
                            sr = registry.store.sync_dataset(pid, full=False)
                    self._send_json({'id': pid, 'sync_result': sr})
                except Exception as e:
                    self._send_json({'error': str(e)}, 400)
            elif self.path == '/api/sync':
                try:
                    with sync_lock:
                        r = registry.store.sync_dataset(int(body['id']), full=bool(body.get('full', False)))
                    self._send_json(r)
                except Exception as e:
                    self._send_json({'error': str(e)}, 400)
            elif self.path == '/api/delete':
                try:
                    registry.store.delete_dataset(int(body['id']))
                    self._send_json({'ok': True})
                except Exception as e:
                    self._send_json({'error': str(e)}, 400)
            elif self.path == '/api/browse-dir':
                try:
                    import tkinter as tk
                    from tkinter import filedialog
                    r = tk.Tk()
                    r.withdraw()
                    r.attributes('-topmost', True)
                    folder = filedialog.askdirectory(title='选择企业微信数据目录（含 Messages1/Info.db 的文件夹）')
                    r.destroy()
                    self._send_json({'path': folder or ''})
                except Exception as e:
                    self._send_json({'error': str(e)}, 400)
            elif self.path == '/api/config':
                try:
                    sec = max(10, int(body.get('auto_interval', 60)))
                    state['auto_interval'] = sec
                    Path(cfg_file).write_text(json.dumps({'auto_interval': sec}), encoding='utf-8')
                    self._send_json({'auto_interval': sec})
                except Exception as e:
                    self._send_json({'error': str(e)}, 400)
            else:
                self._send_json({'error': 'not found'}, 404)

    srv = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f"[企业微信本地服务] 启动成功！控制台: http://127.0.0.1:{port}  MCP接口: http://127.0.0.1:{port}/mcp", flush=True)
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(f'http://127.0.0.1:{port}')).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        state['stop'] = True


def run_stdio(store_dir: str):
    """stdio 模式：MCP 只读缓存库；若 config.json 里有 key+dir 则做一次增量同步后进入服务。"""
    store_dir = os.path.abspath(store_dir)
    registry = ToolRegistry(store_dir)
    cfg_file = os.path.join(store_dir, 'config.json')
    if os.path.exists(cfg_file):
        try:
            cfg = json.loads(Path(cfg_file).read_text(encoding='utf-8'))
            entries = cfg if isinstance(cfg, list) else [cfg]
            for item in entries:
                k = item.get('key_hex', '')
                d = item.get('data_dir', '')
                if not k or not d:
                    continue
                # 复用已有记录或新建并同步（增量）
                existing = [x for x in registry.store.list_datasets() if x['data_dir'] == os.path.abspath(os.path.expanduser(d))]
                pid = existing[0]['id'] if existing else registry.store.add_dataset(item.get('name', '企微'), d, k)
                registry.store.sync_dataset(pid, full=False)
        except Exception as e:
            sys.stderr.write(f"[stdio config] {e}\n")

    proto = McpProtocol(registry)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = proto.handle(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
                sys.stdout.flush()
        except Exception as e:
            sys.stderr.write(f"[stdio] {e}\n")
            sys.stderr.flush()


def main():
    ap = argparse.ArgumentParser(description='企业微信本地数据 MCP 服务')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--data-store', default='', help='本地缓存库保存目录（默认：程序所在目录/wecom_data）')
    ap.add_argument('--stdio', action='store_true', help='以 stdio MCP 模式运行')
    ap.add_argument('--no-browser', action='store_true', help='启动时不自动打开浏览器')
    args = ap.parse_args()

    base = os.path.dirname(os.path.abspath(sys.argv[0]))
    store_dir = args.data_store or os.path.join(base, 'wecom_data')
    if args.stdio:
        run_stdio(store_dir)
    else:
        run_service(store_dir, args.port, open_browser=not args.no_browser)


if __name__ == '__main__':
    main()
