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
            # Invisible documents expose an empty AppleScript file alias.
            file_alias = ""
            if "file alias of" in script and not file_alias:
                raise RuntimeError("Acrobat did not open the requested PDF.")
            return reply

        with patch.object(driver, "osascript", side_effect=mock_acrobat) as script_runner:
            self.assertEqual(driver.run(source, "this.changed=true;return 123;", output), 123)
        script_runner.assert_called_once()
        script = script_runner.call_args.args[0]
        self.assertIn('if (count of documents) is not 0', script)
        self.assertNotIn('file alias of', script)
        self.assertIn(str(source), script)
        self.assertIn(str(output), script)
        pre_save, post_save = script.split('save active doc to (POSIX file outputPath)')
        self.assertIn('set activePath to do script "this.path"', pre_save)
        self.assertIn('if activePath is not sourcePath and activePath is not devicePath', pre_save)
        self.assertIn('set cleanupScript to closeAfterSaveScript', pre_save)
        self.assertIn('set activePath to do script "this.path"', post_save)
        self.assertIn('if activePath is not outputPath and activePath is not outputDevicePath', post_save)
        normal, failure = script.split('on error errorMessage')
        self.assertIn('do script cleanupScript', normal)
        self.assertIn('do script cleanupScript', failure)
        self.assertNotIn('openName', script)

        def prefix(variable):
            line = next(line for line in script.splitlines() if line.startswith(f"set {variable} to "))
            return json.loads(line.split(" & my jsString", 1)[0].removeprefix(f"set {variable} to "))

        def variants(path):
            return [str(path), "/Macintosh HD" + str(path)]

        run_js = prefix("javascript") + json.dumps(variants(source)[1]) + ");"
        close_source = prefix("closePrefix") + json.dumps(variants(source))[1:] + ");"
        close_after_save = prefix("closePrefix") + json.dumps(variants(source) + variants(output))[1:] + ");"
        harness = '''
const [run, active, others] = process.argv.slice(1)
const closed = []
const makeDoc = path => ({path, closeDoc(noSave) { closed.push([path, noSave]) }})
const doc = makeDoc(active)
const app = { activeDocs: JSON.parse(others).map(makeDoc) }
const reply = function () { return eval(run) }.call(doc)
console.log(JSON.stringify({ reply, changed: Boolean(doc.changed), closed }))
'''

        def evaluate(js, path, others=()):
            result = subprocess.run(["node", "-e", harness, js, str(path), json.dumps(others)],
                                    capture_output=True, text=True, check=True)
            return json.loads(result.stdout)

        other = "/Macintosh HD/private/tmp/acrobat-run-b/authored.pdf"
        for path in variants(source):
            self.assertEqual(evaluate(run_js, path),
                             {"reply": "OK:" + reply, "changed": True, "closed": []})
        self.assertEqual(evaluate(run_js, other),
                         {"reply": "WRONG_DOCUMENT", "changed": False, "closed": []})
        for js, owned, active in [
            (close_source, variants(source)[1], variants(source)[1]),
            (close_source, variants(source)[1], other),
            (close_after_save, variants(output)[1], variants(output)[1]),
            (close_after_save, variants(source)[0], variants(source)[0]),
        ]:
            with self.subTest(owned=owned, active=active):
                self.assertEqual(evaluate(js, active, [other, owned]),
                                 {"reply": "CLOSED", "changed": False, "closed": [[owned, True]]})
        self.assertEqual(evaluate(close_source, variants(output)[1], [other]),
                         {"reply": "NOT_FOUND", "changed": False, "closed": []})
        self.assertEqual(evaluate(close_after_save, other),
                         {"reply": "NOT_FOUND", "changed": False, "closed": []})

    def test_busy_acrobat_refusal_propagates_without_a_second_command(self):
        with patch.object(driver, "osascript", side_effect=RuntimeError("Acrobat has a document open")) as runner:
            with self.assertRaisesRegex(RuntimeError, "Acrobat has a document open"):
                driver.run(Path("/private/tmp/acrobat-run-b/authored.pdf"), "return 123;")
        runner.assert_called_once()


if __name__ == "__main__":
    unittest.main()
