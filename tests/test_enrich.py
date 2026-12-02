"""Offline tests against a local fake of api.specstream.ai: nothing leaves the machine and nothing is spent.

    python -m unittest discover -s tests -v
"""

import contextlib
import csv
import io
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import enrich  # noqa: E402
import fake_api  # noqa: E402


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


class EnrichTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, enrich.API = fake_api.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        fake_api.FakeAPI.calls.clear()
        fake_api.FakeAPI.empty_balance = False
        fake_api.FakeAPI.most_in_flight = 0
        os.environ["SPECSTREAM_API_KEY"] = "test_key_placeholder"
        self.dir = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.dir.name, "in.csv")
        self.out = os.path.join(self.dir.name, "out.csv")

    def tearDown(self):
        self.dir.cleanup()

    def run_main(self, *args):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = enrich.main([self.src, self.out, *args])
        return code, err.getvalue()

    def test_names_and_domains_end_to_end(self):
        write_csv(self.src, [
            {"company": "Acme", "domain": ""},
            {"company": "Ignored", "domain": "https://www.globex.com/pricing"},
            {"company": "Nobody At All", "domain": ""},
            {"company": "", "domain": "blocked-site.com"},
            {"company": "", "domain": ""},
        ])
        code, _ = self.run_main("--max-usd", "1")
        self.assertEqual(code, 0)
        rows = read_csv(self.out)
        self.assertEqual(len(rows), 5)
        acme, globex, nobody, blocked, blank = rows
        self.assertEqual(acme["website"], "https://acme.com")
        self.assertEqual(acme["emails"], "sales@acme.com")
        self.assertEqual(acme["linkedin"], "https://www.linkedin.com/company/acme")
        self.assertEqual(acme["x"], "https://x.com/acme")
        self.assertIn("payment software", acme["description"])
        self.assertTrue(acme["sources"].startswith("https://acme.com https://www.linkedin.com/company/acme"))
        self.assertEqual(globex["website"], "https://globex.com")
        self.assertEqual(nobody["website"], "")
        self.assertEqual((blocked["read_status"], blocked["title"], blocked["description"]), ("blocked", "", ""))
        self.assertEqual(blank["website"], "")
        searches = [c for c in fake_api.FakeAPI.calls if c[1] == "/v1/web-search"]
        reads = [c for c in fake_api.FakeAPI.calls if c[1] == "/v1/extract"]
        self.assertEqual(len(searches), 2)
        self.assertEqual(searches[0][2]["speed"], "fast")
        self.assertEqual(len(reads), 1)
        self.assertEqual(reads[0][2]["include"], ["links"])
        self.assertTrue(all(c[3] == "Bearer test_key_placeholder" for c in fake_api.FakeAPI.calls))

    def test_dry_run_needs_no_key_and_calls_nothing(self):
        os.environ.pop("SPECSTREAM_API_KEY")
        write_csv(self.src, [{"name": "Acme"}, {"name": "Globex"}])
        code, err = self.run_main("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("at most $0.0036", err)
        self.assertEqual(fake_api.FakeAPI.calls, [])

    def test_no_key_stops_before_any_call(self):
        os.environ.pop("SPECSTREAM_API_KEY")
        write_csv(self.src, [{"name": "Acme"}])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            enrich.main([self.src, self.out])
        self.assertEqual(fake_api.FakeAPI.calls, [])

    def test_many_rows_run_at_once_in_batches_of_20(self):
        write_csv(self.src, [{"domain": f"site{i}.com"} for i in range(60)])
        code, _ = self.run_main("--concurrency", "8", "--max-usd", "1")
        self.assertEqual(code, 0)
        reads = [c for c in fake_api.FakeAPI.calls if c[1] == "/v1/extract"]
        self.assertEqual([len(c[2]["urls"]) for c in reads], [20, 20, 20])
        self.assertGreater(fake_api.FakeAPI.most_in_flight, 1)
        self.assertEqual(len(read_csv(self.out)), 60)

    def test_retry_on_429_then_success(self):
        fake_api.FakeAPI.busy_once.add("Initech official website")
        write_csv(self.src, [{"company": "Initech"}])
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(read_csv(self.out)[0]["website"], "https://initech.com")

    def test_empty_balance_stops_the_run(self):
        fake_api.FakeAPI.empty_balance = True
        write_csv(self.src, [{"company": "Acme"}])
        code, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("HTTP 402", err)

    def test_budget_stops_before_a_chunk_that_would_pass_it(self):
        write_csv(self.src, [{"company": f"Co{i}"} for i in range(10)])
        code, err = self.run_main("--max-usd", "0.015", "--chunk", "5")
        self.assertEqual(code, 2)
        self.assertIn("--max-usd", err)
        self.assertEqual(len(read_csv(self.out)), 5)

    def test_resume_skips_rows_already_written(self):
        write_csv(self.src, [{"company": "Acme"}, {"company": "Globex"}])
        self.run_main("--max-usd", "1")
        fake_api.FakeAPI.calls.clear()
        write_csv(self.src, [{"company": "Acme"}, {"company": "Globex"}, {"company": "Hooli"}])
        code, err = self.run_main("--max-usd", "1")
        self.assertEqual(code, 0)
        self.assertIn("2 already in", err)
        self.assertEqual([c[2]["q"] for c in fake_api.FakeAPI.calls if c[1] == "/v1/web-search"], ["Hooli official website"])
        self.assertEqual([r["company"] for r in read_csv(self.out)], ["Acme", "Globex", "Hooli"])

    def test_input_columns_are_kept_and_a_rerun_takes_nothing(self):
        write_csv(self.src, [{"website": "acme.com", "description": "our own note", "title": ""},
                             {"website": "www.globex.com", "description": "", "title": "VP"}])
        self.assertEqual(self.run_main("--max-usd", "1")[0], 0)
        rows = read_csv(self.out)
        self.assertEqual([(r["website"], r["description"], r["title"]) for r in rows],
                         [("acme.com", "our own note", ""), ("www.globex.com", "", "VP")])
        self.assertEqual(rows[0]["specstream_website"], "https://acme.com")
        self.assertIn("payment software", rows[0]["specstream_description"])
        self.assertEqual(rows[0]["specstream_title"], "acme.com | Home")
        self.assertEqual(rows[0]["emails"], "sales@acme.com")
        fake_api.FakeAPI.calls.clear()
        code, err = self.run_main("--max-usd", "1")
        self.assertEqual(code, 0)
        self.assertIn("2 already in", err)
        self.assertEqual(fake_api.FakeAPI.calls, [])
        self.assertEqual(len(read_csv(self.out)), 2)

    def test_helpers(self):
        self.assertEqual(enrich.domain_of("HTTPS://WWW.Example.com/a?b"), "example.com")
        self.assertEqual(enrich.pick_website([{"url": None}, {"url": "https://en.wikipedia.org/wiki/X"}]), "")
        self.assertEqual(enrich.describe({"text": None}), "")
        self.assertEqual(enrich.socials({"links": None})["linkedin"], "")

    def test_no_key_in_the_repo(self):
        self.assertIn("SPECSTREAM_API_KEY=your_specstream_key", (ROOT / ".env.example").read_text())
        for path in ROOT.rglob("*"):
            if path.is_file() and ".git" not in path.parts and path.suffix in {".py", ".md", ".example", ".csv"}:
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"ss_(live|test)_[A-Za-z0-9]{16,}", path)


if __name__ == "__main__":
    unittest.main()
