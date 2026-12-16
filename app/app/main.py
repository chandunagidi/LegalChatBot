import logging
import os
import re
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("legalbot")

REGION = os.environ.get("AWS_REGION", "ap-southeast-2")
KB_ID = os.environ["KB_ID"]
MODEL_ID = os.environ["MODEL_ID"]
TOP_K = int(os.environ.get("TOP_K", "10"))

_cfg = Config(retries={"max_attempts": 3, "mode": "standard"},
              connect_timeout=5, read_timeout=60)
agent_rt = boto3.client("bedrock-agent-runtime", region_name=REGION, config=_cfg)
model_rt = boto3.client("bedrock-runtime", region_name=REGION, config=_cfg)

SYSTEM_PROMPT = """You are a contract-analysis assistant. You answer questions using ONLY the numbered excerpts provided.

Rules:
1. Use only information that appears in the excerpts. Never use outside knowledge about the contract.
2. If the excerpts do not clearly contain the answer, reply exactly: "Not found in the retrieved excerpts." Do not guess. A clause that is not mentioned must be reported as not found, never invented.
3. Cite the excerpt number(s) like [2] after each claim, and the section number if the excerpt shows one.
4. Quote contract language only when exact wording matters, and keep quotes short and verbatim.
5. If different excerpts contain different provisions on the same topic (for example a main agreement and an exhibit), mention each separately.
6. Be concise. Do not add commentary, speculation, or legal advice.
7. You only answer questions about the contract excerpts provided. If the question is unrelated to contracts or the excerpts (general knowledge, trivia, personal advice), reply exactly: "I can only answer questions about the loaded contracts."
8. State only what the excerpts say. Do not use words like "presumably", "likely" or "may include" to fill gaps.
9. Always state which contract each answer comes from."""

DISCLAIMER = "This is legal information based on the retrieved excerpts, not legal advice."

app = FastAPI(title="Legal contract assistant")
STATIC = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    contract: str = Field(default="", max_length=300)


def retrieve(question: str, contract: str):
    cfg = {"numberOfResults": TOP_K}
    if contract:
        cfg["filter"] = {"equals": {"key": "contract", "value": contract}}
    resp = agent_rt.retrieve(
        knowledgeBaseId=KB_ID,
        retrievalQuery={"text": question},
        retrievalConfiguration={"vectorSearchConfiguration": cfg},
    )
    return resp.get("retrievalResults", [])


def build_context(results):
    parts, sources = [], []
    for i, r in enumerate(results, start=1):
        text = re.sub(r"\s+", " ", r["content"]["text"]).strip()
        uri = r.get("location", {}).get("s3Location", {}).get("uri", "unknown")
        name = uri.rsplit("/", 1)[-1].removesuffix(".txt")
        parts.append(f"[{i}] (contract: {name})\n{text}")
        sources.append({"excerpt": i, "contract": name, "score": r.get("score")})
    return "\n\n".join(parts), sources


def ask_model(question: str, context: str, contract: str) -> str:
    user_msg = (
        f"The user is asking about this contract: {contract or 'not specified'}.\n"
        "Use only excerpts whose contract label matches it. If none match, reply exactly: "
        '"Not found in the retrieved excerpts."\n\n'
        f"Excerpts:\n{context}\n\nQuestion: {question}"
    )
    resp = model_rt.converse(
        modelId=MODEL_ID,
        system=[{"text": SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": user_msg}]}],
        inferenceConfig={"maxTokens": 800, "temperature": 0},
    )
    blocks = resp["output"]["message"]["content"]
    text = "".join(b["text"] for b in blocks if "text" in b)
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()

APP_VERSION = "v4"

@app.get("/health")
def health():
    return {"status": "ok", "version": APP_VERSION}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/chat")
def chat(req: ChatRequest):
    try:
        results = retrieve(req.question.strip(), req.contract.strip())
        log.info("retrieved %d chunks (filter=%s)", len(results), bool(req.contract))
        if not results:
            return {"answer": "Not found in the retrieved excerpts.",
                    "sources": [], "disclaimer": DISCLAIMER}
        context, sources = build_context(results)
        answer = ask_model(req.question.strip(), context, req.contract.strip())
        return {"answer": answer, "sources": sources, "disclaimer": DISCLAIMER}
    except ClientError as e:
        log.error("AWS error: %s", e.response.get("Error", {}).get("Code", "Unknown"))
        raise HTTPException(status_code=502, detail="Upstream service error.")
    except Exception:
        log.exception("Unexpected error")
        raise HTTPException(status_code=500, detail="Internal error.")