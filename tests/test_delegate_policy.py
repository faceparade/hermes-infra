import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

path=Path(__file__).resolve().parents[1]/"skills/autonomous-ai-agents/safe-delegate-task/scripts/safe_delegate_task.py"
spec=importlib.util.spec_from_file_location("delegate_policy",path)
p=importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
class PolicyTests(unittest.TestCase):
    def test_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); now=int(time.time())+2; name="vendor/model:free"
            def write(k,v): (root/k).write_text(json.dumps(v))
            goal={"goal":"synthetic task"}
            self.assertEqual(p.propose(goal,root,now)["action"],"block")
            prices={k:"0" for k in p.PRICES}
            write("current_free_models.json",{name:{"pricing":prices}})
            write("quarantine.json",{})
            write("quota.json",{})
            write("quota_limits.json",{name:2})
            self.assertEqual(p.propose(goal,root,now)["parameters"]["provider"],"openrouter")
            self.assertEqual(p.propose({**goal,"model":"vendor/model"},root,now)["action"],"block")
            self.assertEqual(p.propose({**goal,"allow_paid":True},root,now)["action"],"block")
            self.assertEqual(p.propose({**goal,"provider":"other"},root,now)["action"],"block")
            write("quarantine.json",{name:{}})
            self.assertEqual(p.propose(goal,root,now)["action"],"block")
            write("quarantine.json",{})
            write("current_free_models.json",{name:{"pricing":{**prices,"prompt":"0.01"}}})
            self.assertEqual(p.propose(goal,root,now)["action"],"block")
            write("current_free_models.json",{name:{"pricing":prices}})
            os.utime(root/"current_free_models.json",(now-p.MAX_AGE-1,now-p.MAX_AGE-1))
            self.assertEqual(p.propose(goal,root,now)["action"],"block")
