"""API Tuần 5 — POST /agent/ask cho F02 (phân tích sprint).

Chạy: uvicorn app.main:app --port 8000 (mock Jira chạy riêng ở
cổng 8001). Mã lỗi: 422 request sai khuôn, 502 OpenAI lỗi.
Trái quyền KHÔNG phải lỗi HTTP ở đây — agent trả lời bình thường
kèm trace ghi rõ lời gọi tool đã bị chặn.
"""

from __future__ import annotations

from datetime import date

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException

from app.schemas import AgentRequest, AgentResponse
from app.services.agent import run_agent
from app.services.llm import UpstreamError

load_dotenv()

app = FastAPI(title="AI Delivery Assistant — W05 Agent (F02)")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/agent/ask", response_model=AgentResponse)
def agent_ask(req: AgentRequest) -> AgentResponse:
    try:
        return run_agent(
            req.question,
            allowed_project=req.allowed_project,
            today=req.today or date.today(),
        )
    except UpstreamError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
