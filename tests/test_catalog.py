"""Many papers: listing their states and archiving the formal record."""

import json
import subprocess

from support import CLI, EXAMPLE, REQUIRED, UTF8, PaperCase

FORMAL = {"spec.json", "paper.md", "answers.json", "handoff.md", "event.json", "session.json"}


class ListAndArchive(PaperCase):
    def make(self, root, name, task_id=None):
        spec = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        if task_id is None:
            spec.pop("task_id", None)
        else:
            spec["task_id"] = task_id
        source = self.tmp / f"{name.replace('/', '-')}.json"
        source.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        target = root / name
        made = subprocess.run([*CLI, "create", str(source), "--out", str(target)], capture_output=True,
                              encoding="utf-8", env=UTF8, check=False)
        self.assertEqual(made.returncode, 0, made.stderr)
        return target

    def listing(self, *args, cwd=None):
        result = subprocess.run([*CLI, "list", *args], capture_output=True, encoding="utf-8", env=UTF8,
                                cwd=cwd, check=False, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_list_reports_every_paper_and_its_state(self):
        root = self.tmp / "workspace" / ".exam-paper"
        ready = self.make(root, "blog/round-01", task_id="blog-migration")
        finished = self.make(root, "blog/round-02", task_id="blog-migration")
        self.directory = finished
        self.assertEqual(self.record({"answers": REQUIRED}).returncode, 0)
        broken = root / "other" / "round-01"
        broken.mkdir(parents=True)
        (broken / "spec.json").write_text("{", encoding="utf-8")

        papers = self.listing(cwd=root.parent)
        by_dir = {paper["directory"]: paper for paper in papers}
        self.assertEqual(len(papers), 3)
        first = by_dir[str(ready.resolve())]
        self.assertEqual((first["status"], first["task_id"], first["round"]), ("ready", "blog-migration", "round-01"))
        second = by_dir[str(finished.resolve())]
        self.assertEqual(second["status"], "submitted")
        self.assertIn("ack", second["next"])
        self.assertIn("error", by_dir[str(broken.resolve())])
        self.assertEqual(self.listing(str(root / "blog")), [p for p in papers if "/blog/" in p["directory"]
                                                             or "\\blog\\" in p["directory"]])

    def test_archive_keeps_the_formal_record_only(self):
        self.directory = self.make(self.tmp / "tmp-papers", "round-07", task_id="blog-migration")
        proc = self.launch()
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 200)
        self.stop(proc)
        refused = self.run_cli("archive", str(self.directory), "--to", str(self.tmp / "archive"))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("未结束", refused.stderr)

        self.assertEqual(self.record({"answers": REQUIRED}).returncode, 0)
        archived = self.run_cli("archive", str(self.directory), "--to", str(self.tmp / "archive"))
        self.assertEqual(archived.returncode, 0, archived.stderr)
        target = self.tmp / "archive" / "blog-migration" / "round-07"
        self.assertEqual(archived.stdout.strip(), str(target.resolve()))
        self.assertEqual({path.name for path in target.iterdir()}, FORMAL)
        self.assertEqual(json.loads((target / "answers.json").read_text("utf-8")), self.read_json("answers.json"))
        # Archiving again refreshes the same record; the archive lists like any paper folder.
        again = self.run_cli("archive", str(self.directory), "--to", str(self.tmp / "archive"))
        self.assertEqual(again.stdout.strip(), str(target.resolve()))
        listed = self.listing(str(self.tmp / "archive"))
        self.assertEqual([(p["status"], p["serving"]) for p in listed], [("submitted", False)])
        # Looking at an archive leaves it as it was.
        self.assertEqual({path.name for path in target.iterdir()}, FORMAL)

    def test_archive_does_not_overwrite_another_paper(self):
        root = self.tmp / "papers"
        first = self.make(root, "a/round-01", task_id="blog-migration")
        second = self.make(root, "b/round-01", task_id="blog-migration")
        destinations = []
        for directory in (first, second):
            self.directory = directory
            self.assertEqual(self.record({"answers": REQUIRED}).returncode, 0)
            archived = self.run_cli("archive", str(directory), "--to", str(self.tmp / "archive"))
            self.assertEqual(archived.returncode, 0, archived.stderr)
            destinations.append(archived.stdout.strip())
        self.assertNotEqual(destinations[0], destinations[1])
        self.assertTrue(destinations[1].endswith(self.read_json("session.json")["paper_id"]))

    def test_task_id_must_be_an_identifier(self):
        spec = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        spec["task_id"] = "博客 迁移"
        source = self.tmp / "bad.json"
        source.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        made = self.run_cli("create", str(source), "--out", str(self.tmp / "bad"))
        self.assertNotEqual(made.returncode, 0)
        self.assertIn("task_id", made.stderr)
