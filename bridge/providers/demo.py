"""演示模式提供商：不读取本机凭据，也不发起真实上游请求。"""
from __future__ import annotations

import time

from ..util import new_id
from .base import Provider, extract_text, sse_chunk


class DemoProvider(Provider):
    key = "demo"
    family = "demo"
    name = "演示模型"
    region = "DEMO"
    region_label = "演示"
    glyph = "D"
    tagline = "模拟账号与模型，不读取真实登录信息"
    order = 1
    builtin = True
    experimental = False
    supports_tools = True

    def scan(self):
        return {
            "found": True,
            "appPath": "",
            "authFile": "",
            "authExists": False,
            "detail": "演示模式：不扫描本机应用与凭据。",
            "region": "DEMO",
        }

    def connect(self, mode="auto", manual=None):
        models = self.apply_model_flags([
            {"id": "demo-chat", "name": "演示对话模型", "billing": "不计费", "tools": True},
            {"id": "demo-reasoning", "name": "演示推理模型", "billing": "不计费", "tools": True, "reasoning": True},
            {"id": "demo-text-only", "name": "演示纯文本模型", "billing": "不计费", "tools": False},
        ])
        return self.set_state(
            status="connected",
            source="demo",
            error="",
            account={"name": "演示账号", "uid": "demo", "detail": "不读取真实登录信息"},
            plan={"planName": "演示套餐", "remaining": 100, "total": 100, "unit": "演示积分",
                  "isPaid": False, "note": "演示数据，不调用真实产品接口。"},
            models=models,
            meta={"appPath": "", "authFile": "", "baseUrl": "", "note": "演示模式不会读取本机登录信息，也不会消耗真实额度。"},
        )

    def refresh(self):
        return self.connect()

    def stream_chat(self, payload, model):
        cid = new_id("chatcmpl-")
        created = int(time.time())
        messages = payload.get("messages") or []
        user_text = ""
        for message in reversed(messages):
            if isinstance(message, dict) and message.get("role") == "user":
                user_text = extract_text(message.get("content"))
                break
        reply = "这是聚合网关演示模型的回复。你输入的是：%s" % (user_text[:120] or "（空消息）")
        if model == "demo-reasoning":
            yield sse_chunk(cid, model, created, delta={"role": "assistant", "reasoning_content": "演示模式：这里显示模拟推理过程。"})
        yield sse_chunk(cid, model, created, delta={"role": "assistant", "content": reply})
        yield sse_chunk(cid, model, created, delta={}, finish_reason="stop", usage={
            "prompt_tokens": len(user_text), "completion_tokens": len(reply), "total_tokens": len(user_text) + len(reply),
        })
