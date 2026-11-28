#!/usr/bin/env python3
"""Fail-closed delegation proposal. Never makes an inference request.

Only exact OpenRouter free routes with fresh, explicit zero pricing metadata
are proposed. This is not an execution guard: actual provider dispatch must
independently verify routing, quota, and billing. No implicit provider.
"""
import json
import re
import stat
import sys
import time
from pathlib import Path
from datetime import date
from decimal import Decimal, InvalidOperation

STATE_DIR = Path.home() / ".hermes" / "cost-guard-state"
MAX_AGE = 26 * 3600
MODEL = re.compile(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+:free\Z")
PRICES = ("prompt", "completion", "request", "image", "web_search", "internal_reasoning")
# No arbitrary pass-through controls, provider overrides, or tool grants.
FIELDS = {"goal", "model", "provider"}

def read_state(path, now, *, fresh=False):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != __import__("os").geteuid() or st.st_mode & 0o022 or st.st_size > 2_000_000:
        raise ValueError("unsafe state")
    if fresh and not 0 <= now-st.st_mtime <= MAX_AGE:
        raise ValueError("stale state")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("invalid state")
    return data

def zero(value):
    if type(value) not in (str,int,float):
        return False
    try:
        return Decimal(str(value)).is_finite() and Decimal(str(value)) == 0
    except (InvalidOperation, ValueError):
        return False

def free_route(name, info):
    if not isinstance(name,str) or not MODEL.fullmatch(name) or not isinstance(info,dict):
        return False
    prices=info.get("pricing")
    return (isinstance(prices,dict) and all(k in prices and zero(prices[k]) for k in PRICES)
            and all(zero(v) for v in prices.values()))

def block():
    return {"action":"block","message":"No independently verified free OpenRouter route available; delegation deferred."}

def propose(payload, root=None, now=None):
    root=Path(root or STATE_DIR)
    now=time.time() if now is None else now
    try:
        if not isinstance(payload,dict) or set(payload)-FIELDS:
            return block()
        goal=payload.get("goal")
        if not isinstance(goal,str) or not goal.strip() or len(goal)>20000:
            return block()
        if payload.get("provider") not in (None,"openrouter"):
            return block()
        free=read_state(root/"current_free_models.json",now,fresh=True)
        quarantine=read_state(root/"quarantine.json",now)
        quota=read_state(root/"quota.json",now)
        limits=read_state(root/"quota_limits.json",now)
        eligible=[]
        for name,info in sorted(free.items()):
            if not free_route(name,info) or name.casefold() in {x.casefold() for x in quarantine}:
                continue
            limit=limits.get(name)
            entry=quota.get(name,{})
            if type(limit) is not int or limit<=0 or not isinstance(entry,dict):
                continue
            count=entry.get("count",0) if entry.get("date")==date.fromtimestamp(now).isoformat() else 0
            if type(count) is int and 0<=count<limit:
                eligible.append(name)
        requested=payload.get("model")
        if requested is not None:
            if not isinstance(requested,str) or requested not in eligible:
                return block()
            chosen=requested
        elif eligible:
            chosen=eligible[0]
        else:
            return block()
        return {"next_action":"delegate_task","parameters":{"goal":goal,"model":chosen,"provider":"openrouter"}}
    except (OSError,ValueError,TypeError,AttributeError):
        return block()

def main():
    try:
        payload=json.load(sys.stdin)
    except (ValueError,OSError):
        payload=None
    print(json.dumps(propose(payload)))

if __name__=="__main__":
    main()
