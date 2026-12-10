"""Ending a paper without a hand-in: cancel, time out, and reminders that never hand in."""

import json
import sys
import time

from support import REQUIRED, PaperCase
from test_wake import HOOK, shell_command


class CancelPaper(PaperCase):
    def test_cancel_a_waiting_paper(self):
        proc = self.launch()
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 200)
        cancelled = self.run_cli("cancel", str(self.directory), "--reason", "需求变了")
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertIn("已取消", cancelled.stdout)
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        receipt = json.loads(output)
        self.assertEqual((receipt["status"], receipt["reason"]), ("cancelled", "需求变了"))
        self.assertEqual(receipt["decisions"][0]["answer"], "parallel")
        self.assertIn("不要按其中的答案继续原任务", self.read("handoff.md"))
        info = self.status()
        self.assertEqual(info["status"], "cancelled")
        self.assertIn("不要按本轮答案继续", info["next"])
        self.assertEqual(self.read_json("event.json")["status"], "cancelled")

        refused = self.record({"answers": REQUIRED})
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("已取消", refused.stderr)
        again = self.run_cli("cancel", str(self.directory))
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("已经结束", again.stderr)

    def test_cancel_a_paper_that_is_not_served(self):
        proc = self.launch()
        self.assertEqual(self.post("draft", 0, {"cutover": "big_bang"})[0], 200)
        self.stop(proc)
        cancelled = self.run_cli("cancel", str(self.directory))
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        receipt = self.read_json("answers.json")
        self.assertEqual((receipt["status"], receipt["decisions"][0]["answer"]), ("cancelled", "big_bang"))
        self.assertEqual(self.status()["status"], "cancelled")


class Timeout(PaperCase):
    def test_a_paper_expires_at_its_deadline(self):
        proc = self.launch("--timeout", "2s")
        state = self.request(self.url + "state")[1]
        self.assertIsNotNone(state["deadline"])
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 200)
        output, errors = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, errors)
        expired = json.loads(output)
        self.assertEqual((expired["status"], expired["missing"]), ("expired", ["scope"]))
        self.assertIn("截止时间", self.read("handoff.md"))
        self.assertEqual(self.status()["status"], "expired")
        # Answers collected in chat still complete an expired paper.
        completed = self.record({"answers": {"scope": ["posts"]}})
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "submitted")

    def test_the_deadline_survives_resume(self):
        proc = self.launch("--timeout", "1h")
        deadline = self.request(self.url + "state")[1]["deadline"]
        self.stop(proc)
        self.launch(command="resume")
        self.assertEqual(self.request(self.url + "state")[1]["deadline"], deadline)
        self.assertEqual(self.status()["deadline"], deadline)

    def test_reminders_are_limited_and_never_hand_in(self):
        hook = self.tmp / "hook.py"
        hook.write_text(HOOK, encoding="utf-8")
        hook_log = self.tmp / "hook.log"
        notify = shell_command(sys.executable, str(hook), str(hook_log))
        proc = self.launch("--remind", "1s", "--remind-max", "2", "--notify", notify)

        def reminders():
            if not hook_log.exists():
                return []
            calls = [json.loads(line) for line in hook_log.read_text(encoding="utf-8").splitlines()]
            return [call["event"] for call in calls if call["type"] == "paper.reminder"]
        self.assertTrue(self.wait_until(lambda: len(reminders()) == 2, timeout=8), reminders())
        time.sleep(1.5)
        sent = reminders()
        self.assertEqual([event["count"] for event in sent], [1, 2])
        self.assertEqual(sent[0]["url"], self.url)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.directory / "answers.json").exists())
        self.assertEqual(self.read("run.log").count("REMINDER_SENT"), 2)
        self.assertNotIn(self.url, self.read("run.log"))
