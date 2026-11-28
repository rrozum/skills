import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("trace_requirements.py")


class TraceQueueTest(unittest.TestCase):
    def test_inventory_validation_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"

            def cli(*arguments):
                return subprocess.run(
                    [sys.executable, str(SCRIPT), str(state_path), *arguments],
                    cwd=root, text=True, encoding="utf-8", capture_output=True,
                )

            for capability in ("b", "a"):
                folder = root / capability
                folder.mkdir()
                (folder / "spec.md").write_text(
                    "## ADDED Requirements\n"
                    f"### Requirement: {capability}\n"
                    "The system SHALL store favorites.\n"
                    "#### Scenario: Save\n- WHEN saved\n- THEN stored\n"
                    "~~~markdown\n### Requirement: Ignored fence\n~~~\n"
                    "<!--\n#### Scenario: Ignored comment\n-->\n"
                    "#### Scenario: Read\n- WHEN opened\n- THEN visible\n",
                    encoding="utf-8",
                )

            self.assertEqual(cli("init", "b", "a").returncode, 0)
            queue = json.loads(state_path.read_text(encoding="utf-8"))
            items = queue["requirements"]
            self.assertEqual([item["title"] for item in items], ["a", "b"])
            self.assertEqual(
                [[scenario["title"] for scenario in item["scenarios"]] for item in items],
                [["Save", "Read"], ["Save", "Read"]],
            )
            self.assertIn("b/spec.md", items[1]["source"])
            first_prompt = cli("next").stdout
            self.assertIn('"id": "R1"', first_prompt)
            self.assertNotIn('"id": "R2"', first_prompt)
            self.assertIn('## Требование', first_prompt)
            self.assertIn('## Форма ответа', first_prompt)
            self.assertIn('"S2": "[Наблюдаемый результат]', first_prompt)
            self.assertNotIn('${requirement}', first_prompt)
            self.assertNotIn('${response_example}', first_prompt)

            response_path = root / "response.json"
            response_path.write_text(
                json.dumps({"id": "R1", "steps": ["save"], "results": {"S1": "ok"}}),
                encoding="utf-8",
            )
            self.assertNotEqual(cli("record", str(response_path)).returncode, 0)
            self.assertEqual(cli("next").stdout, first_prompt)

            runner = root / "runner.py"
            runner.write_text(
                "import json, pathlib, sys\n"
                "prompt = sys.stdin.read()\n"
                "r2 = '\"id\": \"R2\"' in prompt\n"
                "if r2 and not pathlib.Path('resume').exists():\n"
                "    sys.exit(3)\n"
                "assert not (r2 is False and pathlib.Path('resume').exists())\n"
                "print(json.dumps({'id': 'R2' if r2 else 'R1', "
                "'steps': ['NoteService::save'], "
                "'results': {'S1': '[saved](evidence.md#save)', 'S2': 'unverified'}}))\n",
                encoding="utf-8",
            )
            command = ("run", "--", sys.executable, str(runner))
            self.assertNotEqual(cli(*command).returncode, 0)
            self.assertIn('"id": "R2"', cli("next").stdout)
            partial_report = cli("render")
            self.assertNotEqual(partial_report.returncode, 0)
            self.assertEqual(partial_report.stdout, "")

            (root / "resume").touch()
            resumed = cli(*command)
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            report = cli("render")
            self.assertEqual(report.returncode, 0, report.stderr)
            chains = report.stdout.strip().split("\n\n")
            self.assertEqual(len(chains), 2)
            for item, chain in zip(items, chains):
                self.assertTrue(chain.startswith(f"{item['title']} → NoteService::save"))
                self.assertIn("Save: [saved](evidence.md#save); Read: unverified", chain)


if __name__ == "__main__":
    unittest.main()
