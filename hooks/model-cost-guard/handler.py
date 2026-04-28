#!/usr/bin/env python3
"""
model-cost-guard v3 — dynamic allowlist + pricing intelligence.

Hook: pre_tool_call
Blocks delegate_task/cronjob when:
  - model not in current_free_models.json
  - model in quarantine list (confirmed-paid, in grace period)
  - quota exhausted for allowed free models

Loads:
  ~/.hermes/cost-guard-state/current_free_models.json   (live allowlist)
  ~/.hermes/cost-guard-state/quota.json                (daily counters)
  ~/.hermes/cost-guard-state/quota_limits.json         (per-model limits)
  ~/.hermes/cost-guard-state/quarantine.json           (paid models awaiting recheck)
"""

import sys, json, os, datetime
from pathlib import Path

STATE = Path.home() / '.hermes' / 'cost-guard-state'
CURRENT_FILE = STATE / 'current_free_models.json'
QUOTA_FILE = STATE / 'quota.json'
LIMITS_FILE = STATE / 'quota_limits.json'
QUARANTINE_FILE = STATE / 'quarantine.json'
LOG_FILE = STATE / 'substitutions.log'

# Fallback patterns if files missing (partial recoverability)
FALLBACK_PATTERNS = [
    'google/gemini-2.5-flash','google/gemini-1.5-flash','google/gemini-2.0-flash',
    'gpt-4o-mini','gpt-3.5-turbo','claude-3-haiku','claude-instant',
    'llama','mistral','codellama','local','ollama'
]

MODEL_CAPABILITIES = {
    'delegate_task': ['google/gemini-2.5-flash','gpt-4o-mini','claude-3-haiku'],
    'terminal':      ['google/gemini-2.5-flash','gpt-4o-mini'],
    'web_search':    ['google/gemini-2.5-flash','gpt-4o-mini'],
    'code_generation':['gpt-4o-mini','google/gemini-2.5-flash','claude-3-haiku'],
    'research':      ['google/gemini-2.5-flash','gpt-4o-mini'],
    'default':       ['google/gemini-2.5-flash','gpt-4o-mini','claude-3-haiku'],
}
LOCAL_FALLBACKS = ['qwen2.5:3b']  # always allow if installed

def json_safe(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except:
            return default
    return default

def load_allowlist():
    """Return set of model IDs recognized as free.

    Priority:
    1. If allowlist file exists and is valid → use only its entries
    2. If file missing/corrupt → fall back to FALLBACK_PATTERNS only
    """
    # Try to load file; if file absent or empty dict returned, treat as missing
    current = json_safe(CURRENT_FILE, None)
    if current and isinstance(current, dict) and len(current) > 0:
        return {model.lower() for model in current.keys()}

    # Recovery: file missing/corrupt/empty — use static seed patterns
    return {p.lower() for p in FALLBACK_PATTERNS}

def load_quarantine():
    """Return set of models confirmed-paid (temporarily blocked)."""
    q = json_safe(QUARANTINE_FILE, {})
    return set(q.keys())

def get_quota():
    return json_safe(QUOTA_FILE, {})

def save_quota(q):
    QUOTA_FILE.write_text(json.dumps(q, indent=2))

def record_usage(model):
    q = get_quota()
    today = datetime.date.today().isoformat()
    entry = q.get(model, {'date': today, 'count': 0, 'limit': 10000})
    if entry['date'] != today:
        entry = {'date': today, 'count': 0, 'limit': 10000}
    entry['count'] += 1
    q[model] = entry
    save_quota(q)
    return entry

def get_limit(model):
    limits = json_safe(LIMITS_FILE, {})
    # Known limits
    default_limits = {
        'google/gemini-2.5-flash': 10000,
        'google/gemini-1.5-flash': 10000,
        'gpt-4o-mini': 5000,
        'claude-3-haiku': 5000,
        'gpt-3.5-turbo': 10000,
        'claude-instant': 10000,
    }
    return limits.get(model, default_limits.get(model, 10000))

def exhausted(model):
    q = get_quota()
    rec = q.get(model)
    if not rec or rec.get('date') != datetime.date.today().isoformat():
        return False
    return rec['count'] >= get_limit(model)

def suggest_substitute(original_model, tool_name):
    tier = 'high' if any(x in original_model.lower() for x in ['gpt-4','claude-3-opus','step-4']) else 'mid'
    candidates = MODEL_CAPABILITIES.get(tool_name, MODEL_CAPABILITIES['default'])[:]
    # Add local fallbacks
    for local_mod in LOCAL_FALLBACKS:
        if local_mod not in candidates:
            candidates.append(local_mod)
    # Filter by availability: free and not exhausted and not quarantined
    allow = load_allowlist()
    quarantine = load_quarantine()
    available = [c for c in candidates if c.lower() in allow and not exhausted(c) and c.lower() not in quarantine]
    if not available:
        return None
    return available[0]

def log(msg):
    with open(LOG_FILE, 'a') as f:
        f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} | {msg}\n")

def block(message):
    print(json.dumps({"action": "block", "message": message}))
    sys.exit(0)

def handle(event_type, payload):
    """Hook entry point for Hermes gateway.
    
    Returns:
        None to allow, or dict {"action": "block", "message": "..."} to block.
    """
    # Only intercept delegate_task and cronjob tool calls
    tool_name = payload.get('tool_name', '')
    tool_input = payload.get('tool_input', {})
    
    if tool_name not in ('delegate_task', 'cronjob'):
        return None  # not our concern
    
    model = tool_input.get('model')
    if not model:
        # No explicit model — let default model handling proceed
        return None
    
    model_lower = model.lower()
    allow = load_allowlist()
    quarantine = load_quarantine()
    
    # 0. Explicit bypass flag (for deliberate paid model use)
    # Check both top-level payload (rare) and tool_input (normal location)
    if payload.get('allow_paid') or payload.get('bypass_cost_guard') or tool_input.get('allow_paid') or tool_input.get('bypass_cost_guard'):
        log(f"BYPASS requested for {model} — cost guard disabled for this call")
        record_usage(model_lower)
        return None
    
    # 0a. Subscription token protection: auto-block nousresearch/* unless bypassed
    if 'nousresearch' in model_lower:
        sub = suggest_substitute(model, tool_name)
        msg = (f"Model '{model}' uses your limited Nous Research subscription tokens. "
               f"To protect your tool access, it's blocked by default. "
               f"Use an OpenRouter free model (e.g., '{sub}') or pass allow_paid=True to override.")
        log(f"SUBSCRIPTION-BLOCK {model} — use :free OpenRouter models or bypass with allow_paid=True")
        return {"action": "block", "message": msg}
    
    # 1. Quarantine check
    if model_lower in quarantine:
        sub = suggest_substitute(model, tool_name)
        msg = f"Model '{model}' is confirmed paid and quarantined. Substitute: '{sub}'."
        log(f"QUARANTINE {model} → suggest {sub}")
        return {"action": "block", "message": msg}
    
    # 2. Free allowlist check
    is_free = model_lower in allow or 'local' in model_lower or 'ollama' in model_lower
    if not is_free:
        sub = suggest_substitute(model, tool_name)
        if sub:
            log(f"BLOCK {model} → suggest {sub}")
            return {"action": "block", "message": f"Model '{model}' is not free. Substitute with '{sub}'."}
        else:
            return {"action": "block", "message": f"Model '{model}' is not free and no substitutes available."}
    
    # 3. Quota check
    if exhausted(model_lower):
        sub = suggest_substitute(model, tool_name)
        if sub:
            log(f"EXHAUSTED {model} → suggest {sub}")
            return {"action": "block", "message": f"Free model '{model}' quota exhausted. Substitute with '{sub}'."}
        else:
            return {"action": "block", "message": f"Free model '{model}' quota exhausted; no substitutes left."}
    
    # 4. All clear — record usage
    record_usage(model_lower)
    return None


def main():
    try:
        payload = json.load(sys.stdin)
    except:
        sys.exit(0)

    tool = payload.get('tool_name', '')
    ti = payload.get('tool_input', {})
    model = ti.get('model')

    if tool not in ('delegate_task', 'cronjob'):
        sys.exit(0)

    if not model:
        # No explicit model → assume default (handled elsewhere). Let pass.
        sys.exit(0)

    model_lower = model.lower()
    allow = load_allowlist()
    quarantine = load_quarantine()

    # 1. Is model in confirmed-paid quarantine?
    if model_lower in quarantine:
        sub = suggest_substitute(model, tool)
        msg = f"Model '{model}' is confirmed paid and quarantined. Substitute: '{sub}'."
        log(f"QUARANTINE {model} → suggest {sub}")
        block(msg)

    # 2. Is model in current free allowlist OR matches local pattern?
    is_free = model_lower in allow or 'local' in model_lower or 'ollama' in model_lower
    if not is_free:
        sub = suggest_substitute(model, tool)
        if sub:
            log(f"BLOCK {model} → suggest {sub}")
            block(f"Model '{model}' is not free. Substitute with '{sub}'.")
        else:
            block(f"Model '{model}' is not free and no substitutes available.")

    # 3. Model is free — check quota
    if exhausted(model_lower):
        sub = suggest_substitute(model, tool)
        if sub:
            log(f"EXHAUSTED {model} → suggest {sub}")
            block(f"Free model '{model}' quota exhausted. Substitute with '{sub}'.")
        else:
            block(f"Free model '{model}' quota exhausted; no substitutes left.")

    # 4. All clear — record usage and allow
    record_usage(model_lower)
    sys.exit(0)

if __name__ == '__main__':
    main()
