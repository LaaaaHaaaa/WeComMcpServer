#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP 工具 Schema 定义与调用分发（只读本地 SQLite 缓存库，全部走 SQL 索引分页）。"""
import json
from engine import DatasetStore


TOOL_DEFS = [
    {
        "name": "list_datasets",
        "description": "列出本地服务已同步缓存好的企业微信数据集（用户已在服务控制台填 Key+目录）。返回 dataset_id、名称、缓存消息总数、最后同步时间。后续查询都基于本地磁盘缓存库，速度快、内存占用极小。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_sessions",
        "description": "按名称关键词搜索企业微信会话（群聊、私聊），按最近聊天时间排序返回会话列表及消息数量。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "integer", "description": "数据集 ID（来自 list_datasets）"},
                "keyword": {"type": "string", "description": "会话名关键词，可空"},
                "limit": {"type": "integer", "description": "最多返回条数，默认 50"},
                "offset": {"type": "integer", "description": "分页偏移，默认 0"},
            },
            "required": ["dataset_id"],
        },
    },
    {
        "name": "read_session",
        "description": "从本地缓存库读取指定会话的分页聊天记录（带时间、发送人姓名、正文）。只返回当前页数据，避免大内存占用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "integer", "description": "数据集 ID"},
                "session": {"type": "string", "description": "会话名称（支持部分匹配）或会话 ID"},
                "start_date": {"type": "string", "description": "可选起始日期 YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "可选结束日期 YYYY-MM-DD"},
                "sender": {"type": "string", "description": "可选只筛选某发送人姓名"},
                "limit": {"type": "integer", "description": "本次返回条数，默认 100，最大 500"},
                "offset": {"type": "integer", "description": "分页偏移，默认 0"},
            },
            "required": ["dataset_id", "session"],
        },
    },
    {
        "name": "search_messages",
        "description": "通过本地 SQLite FTS5 全文索引高速搜索包含关键词的聊天消息（支持中文子串），只返回命中的分页结果。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "integer", "description": "数据集 ID"},
                "keyword": {"type": "string", "description": "搜索关键词"},
                "session": {"type": "string", "description": "可选限定在某个会话名称内搜索"},
                "start_date": {"type": "string", "description": "可选起始日期 YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "可选结束日期 YYYY-MM-DD"},
                "limit": {"type": "integer", "description": "最多返回条数，默认 50"},
                "offset": {"type": "integer", "description": "分页偏移，默认 0"},
            },
            "required": ["dataset_id", "keyword"],
        },
    },
    {
        "name": "session_context_for_ai",
        "description": "拉取某会话连续对话上下文（[时间] 发送人: 内容），供 AI 做总结、提取待办、分析问题。可通过 limit/offset/日期分段获取。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "integer", "description": "数据集 ID"},
                "session": {"type": "string", "description": "会话名称"},
                "start_date": {"type": "string", "description": "可选起始日期 YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "可选结束日期 YYYY-MM-DD"},
                "limit": {"type": "integer", "description": "拉取条数，默认 150，最大 500"},
                "offset": {"type": "integer", "description": "偏移量（默认 -1 表示取最近 limit 条；传 0 从最早开始）"},
            },
            "required": ["dataset_id", "session"],
        },
    },
    {
        "name": "session_stats",
        "description": "统计某会话的发言人排行与消息总数（SQL GROUP BY 聚合计算）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "integer", "description": "数据集 ID"},
                "session": {"type": "string", "description": "会话名称"},
                "start_date": {"type": "string", "description": "可选起始日期 YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "可选结束日期 YYYY-MM-DD"},
            },
            "required": ["dataset_id", "session"],
        },
    },
]


class ToolRegistry:
    def __init__(self, store_dir: str):
        self.store = DatasetStore(store_dir)

    def list_tools(self):
        return TOOL_DEFS

    def call_tool(self, name: str, args: dict):
        args = args or {}
        try:
            if name == 'list_datasets':
                res = self.store.list_datasets()
            elif name == 'list_sessions':
                res = self.store.list_sessions(int(args['dataset_id']), args.get('keyword', ''),
                                               int(args.get('limit', 50)), int(args.get('offset', 0)))
            elif name == 'read_session':
                res = self.store.read_session(int(args['dataset_id']), args['session'],
                                              args.get('start_date', ''), args.get('end_date', ''),
                                              args.get('sender', ''), int(args.get('limit', 100)),
                                              int(args.get('offset', 0)))
            elif name == 'search_messages':
                res = self.store.search_messages(int(args['dataset_id']), args['keyword'],
                                                 args.get('session', ''), args.get('start_date', ''),
                                                 args.get('end_date', ''), int(args.get('limit', 50)),
                                                 int(args.get('offset', 0)))
            elif name == 'session_context_for_ai':
                pid = int(args['dataset_id'])
                session = args['session']
                limit = min(max(1, int(args.get('limit', 150))), 500)
                offset = int(args.get('offset', -1))
                if offset == -1:
                    full = self.store.read_session(pid, session, args.get('start_date', ''), args.get('end_date', ''), limit=1, offset=0)
                    offset = max(0, full.get('total_matching', 0) - limit)
                res = self.store.read_session(pid, session, args.get('start_date', ''), args.get('end_date', ''), limit=limit, offset=max(offset, 0))
                if 'messages' in res:
                    text = '\n'.join(f"[{m['time']}] {m['sender']}: {m['content']}" for m in res['messages'])
                    res = {
                        'total_matching': res.get('total_matching', 0),
                        'returned': res.get('returned', 0),
                        'offset_used': max(offset, 0),
                        'next_offset': res.get('next_offset'),
                        'context': text,
                    }
            elif name == 'session_stats':
                res = self.store.session_stats(int(args['dataset_id']), args['session'],
                                               args.get('start_date', ''), args.get('end_date', ''))
            else:
                return self._err(f'未知工具: {name}')
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}]}
        except Exception as e:
            return self._err(str(e))

    @staticmethod
    def _err(msg):
        return {"content": [{"type": "text", "text": f"错误: {msg}"}], "isError": True}
