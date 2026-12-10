"""Leaving the answer page: park for later, close to hand in, or keep waiting after a close."""

import json
import time

from support import REQUIRED, PaperCase


class ParkAndClose(PaperCase):
    def assert_still_waiting(self, proc, seconds=2):
        time.sleep(seconds)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.directory / "answers.json").exists())

    def test_park_saves_the_draft_without_handing_in(self):
        proc = self.launch("--close-grace", "1")
        page = self.open_presence("parked-page")
        self.assertEqual(self.post("park", 1, {"cutover": "parallel"})[0], 409)
        self.assertEqual(self.post("park", 0, {"cutover": "parallel"}), (200, {"revision": 1}))
        self.assertEqual(self.read_json("draft.json")["answers"], {"cutover": "parallel"})
        info = self.status()
        self.assertTrue(info["parked"])
        self.assertIn("暂存", info["next"])
        # Closing the parked page, or losing its stream, keeps the paper open.
        self.assertEqual(self.post("leave", 1, {"cutover": "parallel"})[0], 200)
        page.close()
        self.assert_still_waiting(proc)

        # Coming back with the same link clears the parked state.
        state = self.request(self.url + "state")[1]
        self.assertEqual((state["answers"], state["parked"]), ({"cutover": "parallel"}, False))
        self.assertFalse(self.status()["parked"])
        self.assertEqual(self.post("leave", state["revision"], {"cutover": "big_bang"})[0], 200)
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        closed = json.loads(output)
        self.assertEqual((closed["status"], closed["decisions"][0]["answer"]), ("closed", "big_bang"))

    def test_close_action_park_keeps_waiting_after_the_page_closes(self):
        proc = self.launch("--close-grace", "1", "--close-action", "park")
        state = self.request(self.url + "state")[1]
        self.assertEqual((state["close_action"], state["deadline"]), ("park", None))
        self.assertEqual(self.post("leave", 0, {"cutover": "parallel"}), (200, {"revision": 1}))
        self.open_presence("closed-page").close()
        self.assert_still_waiting(proc)
        self.assertEqual(self.read_json("draft.json")["answers"], {"cutover": "parallel"})
        self.stop(proc)

        # resume restores the close action that serve was given.
        resumed = self.launch(command="resume")
        self.assertEqual(self.request(self.url + "state")[1]["close_action"], "park")
        self.assertEqual(self.post("submit", 1, REQUIRED)[0], 200)
        output, errors = resumed.communicate(timeout=5)
        self.assertEqual((resumed.returncode, json.loads(output)["status"]), (0, "submitted"), errors)

    def test_hand_in_is_the_default_close_action(self):
        self.launch()
        self.assertEqual(self.request(self.url + "state")[1]["close_action"], "hand-in")

    def test_unknown_close_action_is_rejected(self):
        bad = self.run_cli("serve", str(self.directory), "--close-action", "ignore", "--no-open")
        self.assertEqual(bad.returncode, 2)
