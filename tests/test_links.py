"""Answer link lifetime: expiry and revocation."""

import json
import time

from support import REQUIRED, PaperCase

JSON = {"Content-Type": "application/json"}


class LinkLifetime(PaperCase):
    def test_an_expired_link_is_refused_until_it_is_renewed(self):
        proc = self.launch("--link-ttl", "1s")
        self.assertEqual(self.request(self.url + "state")[0], 200)
        self.assertIsNotNone(self.status()["link_expires_at"])
        time.sleep(1.5)
        status, body = self.request(self.url + "state")
        self.assertEqual(status, 410)
        self.assertIn("过期", body["error"])
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 410)
        self.assertIsNone(proc.poll())

        renewed = self.run_cli("revoke", str(self.directory))
        self.assertEqual(renewed.returncode, 0, renewed.stderr)
        self.url = renewed.stdout.strip().splitlines()[-1]
        self.assertEqual(self.request(self.url + "state")[0], 200)

    def test_revoke_replaces_a_link_in_use(self):
        proc = self.launch()
        old_url = self.url
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 200)
        revoked = self.run_cli("revoke", str(self.directory))
        self.assertEqual(revoked.returncode, 0, revoked.stderr)
        self.url = revoked.stdout.strip().splitlines()[-1]
        self.assertNotEqual(self.url, old_url)
        status, body = self.request(old_url + "state")
        self.assertEqual(status, 410)
        self.assertIn("撤销", body["error"])
        state = self.request(self.url + "state")[1]
        self.assertEqual((state["answers"], state["revision"]), ({"cutover": "parallel"}, 1))
        self.assertIn(self.url, self.read("paper.md"))
        self.assertNotIn(old_url, self.read("paper.md"))
        self.assertEqual(self.status()["url"], self.url)
        self.assertEqual(self.post("submit", 1, REQUIRED)[0], 200)
        output, errors = proc.communicate(timeout=5)
        self.assertEqual((proc.returncode, json.loads(output)["status"]), (0, "submitted"), errors)

    def test_revoke_while_not_served_changes_the_next_link(self):
        proc = self.launch()
        old_url = self.url
        self.stop(proc)
        revoked = self.run_cli("revoke", str(self.directory))
        self.assertEqual(revoked.returncode, 0, revoked.stderr)
        self.assertIn("resume", revoked.stdout)
        self.launch(command="resume")
        self.assertNotEqual(self.url, old_url)
        self.assertEqual(self.request(old_url + "state")[0], 410)

    def test_a_finished_paper_has_no_link_to_revoke(self):
        self.assertEqual(self.record({"answers": REQUIRED}).returncode, 0)
        refused = self.run_cli("revoke", str(self.directory))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("已经结束", refused.stderr)
