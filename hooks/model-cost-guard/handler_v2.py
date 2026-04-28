#!/usr/bin/env python3
"""
model-cost-guard v2 — smart suggestion + quota tracking.

Cannot rewrite tool_input (framework limitation), but can:
- Block with a helpful substitution message
- Track quota for free models (circuit breaker)
- Suggest the best free alternate based on tool type
"""

import sys, json, os
from datetime import date, datetime
from pathlib import Path

STATE_DIR = Path.home() / '.hermes' / 'cost-guard-state'
STATE_DIR.mkdir(parents=True, exist_ok=True)
QUOTA_FILE = STATE_DIR / 'quota.json'
LOG_FILE = STATE_DIR / 'substitutions.log'

FREE_PATTERNS = [
    'google/gemini-2.5-flash','google/gemini-1.5-flash','google/gemini-2.0-flash',
    'gpt-4o-mini','gpt-3.5-turbo','claude-3-haiku','claude-instant',
    'llama','mistral','codellama','local','ollama'
]
def is_free(m):
    if not m: return False
    ml=m.lower()
    return any(p in ml for p in FREE_PATTERNS) or 'local' in ml

MODEL_CAPABILITIES = {
    'delegate_task': ['google/gemini-2.5-flash','gpt-4o-mini','claude-3-haiku'],
    'terminal':      ['google/gemini-2.5-flash','gpt-4o-mini'],
    'web_search':    ['google/gemini-2.5-flash','gpt-4o-mini'],
    'code_generation':['gpt-4o-mini','google/gemini-2.5-flash','claude-3-haiku'],
    'research':      ['google/gemini-2.5-flash','gpt-4o-mini'],
    'default':       ['google/gemini-2.5-flash','gpt-4o-mini','claude-3-haiku'],
}

def get_quota():
    if QUOTA_FILE.exists():
        return json.loads(QUOTA_FILE.read_text())
    return {}
def save_quota(q):
    QUOTA_FILE.write_text(json.dumps(q, indent=2))
def record(model):
    q=get_quota(); today=date.today().isoformat()
    e=q.get(model,{'date':today,'count':0,'limit':10000})
    if e['date']!=today: e={'date':today,'count':0,'limit':10000}
    e['count']+=1; q[model]=e; save_quota(q); return e
def exhausted(model):
    e=get_quota().get(model)
    if not e or e['date']!=date.today().isoformat(): return False
    # load limits
    limits={}
    lfile=STATE_DIR/'quota_limits.json'
    if lfile.exists(): limits=json.loads(lfile.read_text())
    limit=limits.get(model,10000)
    return e['count']>=limit

def suggest_substitute(original_model, tool_name, tool_input):
    """Pick best free model that is not exhausted."""
    tier='high' if any(x in original_model.lower() for x in ['gpt-4','claude-3-opus','step-4']) else 'mid'
    candidates=MODEL_CAPABILITIES.get(tool_name, MODEL_CAPABILITIES['default'])
    # skip exhausted
    available=[c for c in candidates if not exhausted(c)]
    if not available:
        return None
    if tier=='high':
        return available[0]
    return available[0]  # for now best is first

def log(msg):
    with open(LOG_FILE,'a') as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} | {msg}\n")

def main():
    payload=json.load(sys.stdin)
    tool=payload.get('tool_name','')
    ti=payload.get('tool_input',{})
    model=ti.get('model')
    if tool not in ('delegate_task','cronjob'):
        sys.exit(0)
    if not model:
        sys.exit(0)  # no model → default (assume free)
    if is_free(model):
        record(model)
        sys.exit(0)
    # Paid model block with suggestion
    sub=suggest_substitute(model,tool,ti)
    if sub:
        log(f"BLOCK {model} → suggest {sub}")
        block={
            "action":"block",
            "message":f"Model '{model}' is not free. Substitute with free model '{sub}' instead. Update your code to use model="{sub}"."
        }
        print(json.dumps(block))
    else:
        log(f"BLOCK {model} → all substitutes exhausted")
        block={
            "action":"block",
            "message":f"Model '{model}' is paid and all free substitutes are quota-exhausted. Try again tomorrow or adjust quota limits."
        }
        print(json.dumps(block))
    sys.exit(0)

if __name__=='__main__':
    main()
