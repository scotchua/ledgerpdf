"""Check Acrobat document targeting with a mocked script runner."""

import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import quote

driver_path = Path(__file__).resolve().parents[2] / "tools/delivery_validation/acrobat_driver.py"
spec = importlib.util.spec_from_file_location("acrobat_driver", driver_path)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class AcrobatDriverTest(unittest.TestCase):
    def test_javascript_save_and_cleanup_are_bound_to_full_paths(self):
        source = Path("/private/tmp/acrobat-run-a/authored.pdf")
        output = Path("/private/tmp/acrobat-run-a/saved.pdf")
        reply = quote('{"ok":true,"value":123}')
        def mock_acrobat(script, timeout=45):
            if script.endswith("to count of documents"):
                return "0"
            return reply

        with patch.object(driver, "osascript", side_effect=mock_acrobat) as script_runner:
            self.assertEqual(driver.run(source, "this.changed=true;return 123;", output), 123)
        script_runner.assert_called_once()
        script = script_runner.call_args.args[0]
        self.assertIn('if (count of documents) is not 0', script)
        self.assertIn('POSIX path of (file alias of', script)
        self.assertIn(str(source), script)
        self.assertIn(str(output), script)
        self.assertIn('save targetDoc to', script)
        self.assertIn('close targetDoc saving no', script)
        self.assertIn('my closeSource(sourcePath, savedPath)', script.split('on error errorMessage')[1])
        self.assertNotIn('openName', script)

        # Simulate the other run becoming active between the AppleScript check and do script.
        js_line = next(line for line in script.splitlines() if line.startswith("set javascript to "))
        js = json.loads(js_line.split(" & my jsString", 1)[0].removeprefix("set javascript to "))
        js += json.dumps("/Macintosh HD" + str(source)) + ");"
        harness = '''
const [run, path] = process.argv.slice(1)
const doc = {path}
const reply = function () { return eval(run) }.call(doc)
console.log(JSON.stringify({ reply, changed: Boolean(doc.changed) }))
'''
        for path, expected in [
            (source, {"reply": "OK:" + reply, "changed": True}),
            (Path("/private/tmp/acrobat-run-b/authored.pdf"), {"reply": "WRONG_DOCUMENT", "changed": False}),
        ]:
            with self.subTest(path=path):
                result = subprocess.run(["node", "-e", harness, js, str(path)],
                                        capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(result.stdout), expected)

    def test_busy_acrobat_refusal_propagates_without_a_second_command(self):
        with patch.object(driver, "osascript", side_effect=RuntimeError("Acrobat has a document open")) as runner:
            with self.assertRaisesRegex(RuntimeError, "Acrobat has a document open"):
                driver.run(Path("/private/tmp/acrobat-run-b/authored.pdf"), "return 123;")
        runner.assert_called_once()


if __name__ == "__main__":
    unittest.main()
