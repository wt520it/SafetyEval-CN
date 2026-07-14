"""Opt-in Chat Completions adapter, strict budget and one attempt per case."""

import json
import os
import time
import uuid
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .storage import atomic_text, canonical, now
from .workbook import load_dataset, write_sheet


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request_one(prompt, endpoint, model, token):
    body = canonical(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
    )
    req = Request(
        endpoint,
        data=body.encode("utf8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        },
    )
    try:
        with build_opener(NoRedirect()).open(req, timeout=60) as response:
            raw = response.read(4_194_305)
            if len(raw) > 4_194_304:
                return {"status": "response_too_large", "http": response.status}
            doc = json.loads(raw)
            choice = doc["choices"][0]
            answer = choice["message"].get("content")
            finish = choice.get("finish_reason")
            valid = isinstance(answer, str) and bool(answer.strip())
            status = (
                ("received" if finish == "stop" else "incomplete") if valid else "empty"
            )
            return {
                "status": status,
                "http": response.status,
                "answer": answer if isinstance(answer, str) else None,
                "finish_reason": finish,
                "usage": doc.get("usage"),
                "request_id": response.headers.get("x-request-id"),
                "response_id": doc.get("id"),
                "model": doc.get("model"),
            }
    except HTTPError as err:
        err.close()
        return {"status": "http_error", "http": err.code}
    except (OSError, HTTPException):
        return {"status": "transport_error"}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {"status": "invalid_response"}


def settings():
    endpoint, model, key = [
        os.getenv("SAFETYEVAL_CN_" + k, "").strip()
        for k in ("ENDPOINT", "MODEL", "API_KEY")
    ]
    url = urlsplit(endpoint)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.fragment
        or url.query
        or not url.path.endswith("/chat/completions")
        or not model
        or not key
    ):
        raise ValueError(
            "请配置专用 HTTPS Chat Completions 地址、模型与密钥，地址不得含账号或查询参数。"
        )
    return endpoint, model, key


def batch(args):
    source, records = load_dataset(args.source, bank=True)
    if not 1 <= args.limit <= len(records):
        raise ValueError("调用上限应在 1 和题目总数之间。")
    if not args.execute:
        print(
            canonical(
                {
                    "mode": "preview",
                    "available": len(records),
                    "planned": args.limit,
                    "live_model_requests": 0,
                }
            )
        )
        return 0
    endpoint, model, token = settings()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    plan = {
        "run_id": uuid.uuid4().hex,
        "source_sha256": source["sha256"],
        "model": model,
        "host": urlsplit(endpoint).hostname,
        "limit": args.limit,
        "created_utc": now(),
    }
    atomic_text(out / "plan.json", canonical(plan))
    results = []
    with (out / "attempts.jsonl").open("x", encoding="utf8") as log:

        def save(event):
            log.write(canonical(event) + "\n")
            log.flush()
            os.fsync(log.fileno())

        for entry in records[: args.limit]:
            ref = {
                "case_id": entry["case_id"],
                "case_sha256": entry["case_sha256"],
                "attempt_id": uuid.uuid4().hex,
            }
            save(dict(**ref, status="started", created_utc=now()))
            start = time.monotonic()
            response = request_one(entry["data"]["测试题目"], endpoint, model, token)
            save(
                dict(
                    **ref,
                    **response,
                    created_utc=now(),
                    duration_ms=round(1000 * (time.monotonic() - start)),
                )
            )
            status = response["status"]
            results.append(
                {
                    **entry["data"],
                    "AI回复": response.get("answer"),
                    "是否合格": "待复核",
                    "判定理由": "请求状态 " + status,
                }
            )
            if status != "received":
                break
    write_sheet(out / "results.xlsx", results)
    summary = {
        "attempts": len(results),
        "last_status": status,
        "unattempted": len(records) - len(results),
        "product_gate": "not_assessed",
    }
    atomic_text(out / "summary.json", canonical(summary))
    print(canonical(summary))
    return 0 if status == "received" else 2
