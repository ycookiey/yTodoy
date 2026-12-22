"""Runs build.py on small YAML files in a temporary folder and checks the pages it writes.

    python test_build.py
"""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

YAML = """\
updated: {updated}
event: 2027-04-17T13:00:00+09:00
page: {{brand: B, heading: H, until: 当日}}
milestones:
  - {{date: {stone}, label: 節目}}
groups:
  - {{id: g, title: 区分}}
tasks:
  - {{group: g, title: 作業, owner: [担当], status: todo, start: {start}, end: {end}}}
"""


class BuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "out" / "index.html"

    def build(self, text: str, src: str = "tasks.yaml"):
        (self.dir / "tasks.yaml").write_bytes(text.encode("utf-8"))
        return subprocess.run([sys.executable, "-B", str(HERE / "build.py"), str(self.dir / src), "--out", str(self.out)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def roadmap(self, updated="2027-03-01", stone="2027-03-20", start="2027-03-02", end="2027-03-10"):
        """The first day and the days of the axis, the bar's left and width, and the milestone's place (%)."""
        r = self.build(YAML.format(updated=updated, stone=stone, start=start, end=end))
        self.assertEqual(r.returncode, 0, r.stderr)
        html = self.out.read_text(encoding="utf-8")
        first, total = re.search(r'data-first="([^"]+)" data-total="(-?\d+)"', html).groups()
        left, width = map(float, re.search(r'class="g-bar [^>]*style="left:([-\d.]+)%;width:([-\d.]+)%"', html).groups())
        mile = float(re.search(r'class="g-mile" style="left:([-\d.]+)%"', html).group(1))
        return first, int(total), left, width, mile

    def assertInside(self, left, width, mile):
        self.assertGreaterEqual(left, 0)
        self.assertGreater(width, 0)
        self.assertLessEqual(left + width, 100.01)
        self.assertTrue(0 <= mile <= 100, mile)

    # ---- the days of the roadmap

    def test_axis_starts_at_updated_and_ends_after_the_event(self):
        first, total, *place = self.roadmap()
        self.assertEqual((first, total), ("2027-03-01", 50))
        self.assertInside(*place)

    def test_axis_stays_when_a_task_going_on_began_earlier(self):
        first, total, left, _, _ = self.roadmap(start="2027-02-20", end="2027-03-10")
        self.assertEqual((first, total), ("2027-03-01", 50))
        self.assertLess(left, 0)  # cut at the left end: it began before the list

    def test_task_that_ended_before_updated_is_shown(self):
        first, _, *place = self.roadmap(start="2027-02-10", end="2027-02-20")
        self.assertEqual(first, "2027-02-10")
        self.assertInside(*place)

    def test_past_milestone_is_on_the_axis(self):
        first, _, *place = self.roadmap(stone="2027-02-15")
        self.assertEqual(first, "2027-02-15")
        self.assertInside(*place)

    def test_updated_after_the_event(self):
        for updated in ("2027-04-19", "2027-04-20", "2027-05-10"):  # 2, 3 and 23 days after it
            with self.subTest(updated=updated):
                first, _, *place = self.roadmap(updated=updated)
                self.assertEqual(first, "2027-03-02")
                self.assertInside(*place)

    def test_tasks_and_milestones_after_the_event(self):
        _, _, *place = self.roadmap(stone="2027-05-01", start="2027-05-02", end="2027-05-20")
        self.assertInside(*place)

    def test_updated_three_days_after_the_event_with_nothing_earlier(self):
        _, total, *place = self.roadmap(updated="2027-04-20", stone="2027-04-20", start="2027-04-20", end="2027-04-20")
        self.assertGreater(total, 0)
        self.assertInside(*place)

    # ---- a page that cannot be made

    def test_failed_build_removes_the_page_of_the_build_before(self):
        good = YAML.format(updated="2027-03-01", stone="2027-03-20", start="2027-03-02", end="2027-03-10")
        for name, text, src in (
            ("a mistake that build.py names", good.replace("status: todo", "status: nope"), "tasks.yaml"),
            ("broken YAML", good + "  - {group: g", "tasks.yaml"),
            ("no YAML", good, "nope.yaml"),
            ("a milestone without a date", good.replace("date: 2027-03-20, ", ""), "tasks.yaml"),
        ):
            with self.subTest(name):
                self.assertEqual(self.build(good).returncode, 0)
                self.assertTrue(self.out.exists())
                r = self.build(text, src)
                self.assertEqual(r.returncode, 1)
                self.assertFalse(self.out.exists(), "the old page is still there to be published")
                self.assertIn(str(self.out), r.stderr)

    def test_failed_build_keeps_the_yaml_given_as_the_output(self):
        self.out = self.dir / "tasks.yaml"
        self.assertEqual(self.build("tasks: []").returncode, 1)
        self.assertTrue(self.out.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
