"""Optional on-demand local-worker LM Studio Q&A client for interactive strategy advice."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from ats_advisor.config import AdvisorConfig
from ats_advisor.models import AdvisorReport


def ask_local_strategist(
    question: str,
    report: AdvisorReport | None,
    config: AdvisorConfig,
) -> dict[str, Any]:
    compact_ctx = {}
    if report is not None:
        compact_ctx = {
            "summary": report.summary,
            "alerts": [a.to_dict() for a in report.alerts[:6]],
            "decisions": [
                {"title": d.title, "best": d.best_option, "summary": d.action_summary}
                for d in report.decisions
            ],
            "bottlenecks": report.workforce_plan.get("bottlenecks", [])[:5],
            "win_roadmap": report.win_roadmap,
        }

    payload = {
        "model": config.llm_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是《风暴之城》(Against the Storm) 高阶总督与数值优化专家。"
                    "请严格依据提供的实时定居点数据与数学求解结果，用简洁中文给出可立即执行的操作建议，不要编造不存在的数值。"
                ),
            },
            {
                "role": "user",
                "content": f"当前战局摘要:\n{json.dumps(compact_ctx, ensure_ascii=False)}\n\n玩家问题: {question}",
            },
        ],
        "temperature": 0.2,
        "max_tokens": 1024,
    }
    try:
        req = urllib.request.Request(
            f"{config.llm_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            answer = data["choices"][0]["message"]["content"]
            return {"ok": True, "model": config.llm_model, "answer": answer}
    except Exception as exc:
        return {"ok": False, "error": f"本地 AI 服务不可用 ({config.llm_url}): {exc}"}
