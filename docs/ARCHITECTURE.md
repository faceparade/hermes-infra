# Architecture: Free Model Guard & Hot-Swap

## Overview

Every call to `delegate_task` flows through two layers before hitting an LLM:

```
delegate_task() call
        ↓
[~/.local/bin/safe_delegate_task wrapper]
        ↓
[safe_delegate_task.py inner script]
        ↓
[Hermes model-cost-guard hook]
        ↓
LLM provider (OpenRouter)
```
