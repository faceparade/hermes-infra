#!/usr/bin/env python3
"""
safe_delegate_task — cost-guarded, quota-aware wrapper around delegate_task.

This script is intended to be used via delegate_task itself, like:
  delegate_task(goal="...", script="safe_delegate_task.py", ...)

It intercepts the passed model, applies the cost guard + quota logic,
and then invokes delegate_task internally with a safe model.

Design: This script runs as a subagent. Its job is to re-dispatched
to another subagent with a corrected model. The outer Hermes instance
sees only the initial delegate_task call; the inner one is nested.
"""

import sys
import json
import os
from pathlib import Path
from datetime import date

STATE_DIR = Path.home() / '.hermes' / 'cost-guard-state'
STATE_DIR.mkdir(parents=True, exist_ok=True)
QUOTA_FILE = STATE_DIR / 'quota.json'
ROTATE_FILE = STATE_DIR / 'round_robin.json'


def load_allowlist():
    """Load current free models allowlist from cost guard state."""
    allowlist_path = STATE_DIR / 'current_free_models.json'
    if allowlist_path.exists():
        try:
            data = json.loads(allowlist_path.read_text())
            # Return set of lowercased model IDs
            return {k.lower() for k in data.keys()}
        except:
            pass
    return set()

def load_quarantine():
    """Load quarantined models from cost guard state."""
    path = STATE_DIR / 'quarantine.json'
    if path.exists():
        try:
            data = json.loads(path.read_text())
            return {k.lower() for k in data.keys()}
        except:
            pass
    return set()

PREFERRED_MODELS = [
    "google/gemini-2.5-flash",
    "google/gemini-1.5-flash",
    "gpt-4o-mini",
    "claude-3-haiku",
]

def get_model_pool():
    """Build model pool from dynamic allowlist, preferring known models first."""
    allowlist_path = STATE_DIR / 'current_free_models.json'
    dynamic_models = []
    if allowlist_path.exists():
        try:
            data = json.loads(allowlist_path.read_text())
            dynamic_models = list(data.keys())
        except Exception:
            pass
    pool = [m for m in PREFERRED_MODELS if m in dynamic_models]
    for m in dynamic_models:
        if m not in pool:
            pool.append(m)
    if not pool:
        pool = PREFERRED_MODELS[:]
    return pool


FREE_PATTERNS = [
    'google/gemini', 'gpt-4o-mini', 'claude-3-haiku',
    'llama', 'mistral', 'local', 'ollama'
]

def model_is_free(name):
    """Check if a model is free according to patterns OR dynamic allowlist."""
    if not name:
        return False
    nl = name.lower()
    # Hardcoded legacy patterns
    if any(p in nl for p in FREE_PATTERNS):
        return True
    # Check dynamic allowlist from cost guard
    allowlist = load_allowlist()
    return nl in allowlist

def read_quota():
    if QUOTA_FILE.exists():
        return json.loads(QUOTA_FILE.read_text())
    return {}

def write_quota(q):
    QUOTA_FILE.write_text(json.dumps(q, indent=2))

def inc_quota(model):
    today = date.today().isoformat()
    q = read_quota()
    entry = q.get(model, {'date': today, 'count': 0})
    if entry['date'] != today:
        entry = {'date': today, 'count': 0}
    entry['count'] += 1
    q[model] = entry
    write_quota(q)
    return entry

def get_limits():
    # Load from central cost guard state quota_limits.json
    limits_path = STATE_DIR / 'quota_limits.json'
    if limits_path.exists():
        try:
            return json.loads(limits_path.read_text())
        except:
            pass
    return {}

def model_exhausted(model):
    q = read_quota()
    entry = q.get(model)
    if not entry:
        return False
    if entry['date'] != date.today().isoformat():
        return False
    limit = get_limits().get(model, 10000)
    return entry['count'] >= limit

def pick_model():
    """Round-robin over pool, skipping exhausted and quarantined models."""
    state_path = ROTATE_FILE
    if state_path.exists():
        state = json.loads(state_path.read_text())
    else:
        state = {"next": 0}

    pool = get_model_pool()
    quarantine = load_quarantine()
    for _ in range(len(pool)):
        idx = state['next'] % len(pool)
        candidate = pool[idx]
        # Skip if quarantined or exhausted
        if candidate.lower() not in quarantine and not model_exhausted(candidate):
            state['next'] = (idx + 1) % len(pool)
            state_path.write_text(json.dumps(state))
            return candidate
        # skip to next
        state['next'] = (idx + 1) % len(pool)
    # All exhausted or quarantined?
    return None

def main():
    # Read caller's payload
    payload = json.load(sys.stdin)
    goal = payload.get('goal', '')
    original_model = payload.get('model')
    original_provider = payload.get('provider')
    other = {k: v for k, v in payload.items() if k not in ('goal', 'model', 'provider')}

    chosen = None
    reason = ""

    if original_model and model_is_free(original_model) and not model_exhausted(original_model):
        # User passed a good free model with quota — respect it
        chosen = original_model
        reason = "user-specified-free-model"
    else:
        # Pick from pool
        chosen = pick_model()
        reason = "auto-selected"

    if not chosen:
        # All exhausted — block with message
        result = {
            "action": "block",
            "message": "All free-tier model quotas exhausted for today. Try again tomorrow or increase quota limits in ~/.hermes/skills/autonomous-ai-agents/safe-delegate-task/scripts/quota_limits.json"
        }
        print(json.dumps(result))
        sys.exit(0)

    # Quota tracking delegated to cost guard hook (invoked on actual delegate_task execution)

    # Log the decision
    log_path = STATE_DIR / 'safe_delegate.log'
    ts = datetime.now().isoformat(timespec='seconds')
    log_line = f"{ts} | original={original_model or 'none'} | chosen={chosen} | reason={reason}\n"
    log_path.open('a').write(log_line)

    # Re-invoke delegate_task with corrected model
    # Build a new payload for the nested delegate call
    inner = {
        "goal": goal,
        "model": chosen,
        "provider": None,  # let Hermes infer from model
    }
    inner.update(other)

    # Print the nested delegate_task call as the result of this script
    # Hermes will see this as: we want to run another subagent
    output = {
        "next_action": "delegate_task",
        "parameters": inner
    }
    print(json.dumps(output))
    sys.exit(0)

if __name__ == '__main__':
    from datetime import date, datetime
    main()