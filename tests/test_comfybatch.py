"""Tests for comfybatch. Run: python3 -m unittest discover -s tests -v"""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import comfybatch  # noqa: E402

WORKFLOW = {
    "3": {"class_type": "KSampler",
          "inputs": {"seed": 1, "steps": 20, "model": ["4", 0]}},
    "4": {"class_type": "CheckpointLoaderSimple",
          "inputs": {"ckpt_name": "model.safetensors"}},
    "5": {"class_type": "EmptyLatentImage",
          "inputs": {"width": 512, "height": 512, "batch_size": 1}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive"}},
    "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
    "8": {"class_type": "SaveImage", "inputs": {"images": ["3", 0]}},
}


class FakeComfy(BaseHTTPRequestHandler):
    prompts = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        FakeComfy.prompts.append(body)
        self.send_json({"prompt_id": "p1"})

    def do_GET(self):
        if self.path.startswith("/history/p1"):
            self.send_json({"p1": {
                "outputs": {"8": {"images": [
                    {"filename": "a.png", "subfolder": "", "type": "output"},
                    {"filename": "b.png", "subfolder": "", "type": "output"},
                ]}},
                "status": {"completed": True, "status_str": "success"},
            }})
        elif self.path.startswith("/view"):
            raw = b"\x89PNG\r\n\x1a\nfake"
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        else:
            self.send_error(404)

    def send_json(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def start_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:%d" % server.server_address[1]


class TestRows(unittest.TestCase):
    def write(self, text):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                          encoding="utf-8")
        tmp.write(text)
        tmp.close()
        self.addCleanup(os.remove, tmp.name)
        return tmp.name

    def test_defaults(self):
        path = self.write("prompt\nA red chair\n")
        rows = comfybatch.load_rows(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["seed"], 0)
        self.assertEqual(rows[0]["steps"], 20)
        self.assertEqual(rows[0]["width"], 512)
        self.assertEqual(rows[0]["negative"], "")

    def test_values(self):
        path = self.write(
            "prompt,negative,seed,steps,width,height\n"
            "A chair,blurry,42,30,768,1024\n")
        row = comfybatch.load_rows(path)[0]
        self.assertEqual(row["seed"], 42)
        self.assertEqual(row["steps"], 30)
        self.assertEqual(row["width"], 768)
        self.assertEqual(row["height"], 1024)

    def test_missing_prompt_column(self):
        path = self.write("text\nA chair\n")
        with self.assertRaises(comfybatch.UsageError):
            comfybatch.load_rows(path)

    def test_bad_number(self):
        path = self.write("prompt,steps\nA chair,many\n")
        with self.assertRaises(comfybatch.UsageError):
            comfybatch.load_rows(path)

    def test_empty_rows(self):
        path = self.write("prompt\n\n")
        with self.assertRaises(comfybatch.UsageError):
            comfybatch.load_rows(path)

    def test_missing_file(self):
        with self.assertRaises(comfybatch.UsageError):
            comfybatch.load_rows("/no/such/file.csv")


class TestPatch(unittest.TestCase):
    def row(self, **kw):
        base = {"prompt": "new positive", "negative": "new negative",
                "seed": 7, "steps": 12, "width": 640, "height": 480}
        base.update(kw)
        return base

    def test_patch_by_order(self):
        wf = comfybatch.patch_workflow(WORKFLOW, self.row())
        self.assertEqual(wf["6"]["inputs"]["text"], "new positive")
        self.assertEqual(wf["7"]["inputs"]["text"], "new negative")

    def test_patch_node_override(self):
        wf = comfybatch.patch_workflow(WORKFLOW, self.row(),
                                       positive_node="7", negative_node="6")
        self.assertEqual(wf["7"]["inputs"]["text"], "new positive")
        self.assertEqual(wf["6"]["inputs"]["text"], "new negative")

    def test_patch_sampler_and_latent(self):
        wf = comfybatch.patch_workflow(WORKFLOW, self.row())
        self.assertEqual(wf["3"]["inputs"]["seed"], 7)
        self.assertEqual(wf["3"]["inputs"]["steps"], 12)
        self.assertEqual(wf["5"]["inputs"]["width"], 640)
        self.assertEqual(wf["5"]["inputs"]["height"], 480)

    def test_original_not_changed(self):
        comfybatch.patch_workflow(WORKFLOW, self.row())
        self.assertEqual(WORKFLOW["6"]["inputs"]["text"], "old positive")
        self.assertEqual(WORKFLOW["3"]["inputs"]["seed"], 1)

    def test_single_clip_node(self):
        wf = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}}}
        out = comfybatch.patch_workflow(wf, self.row())
        self.assertEqual(out["1"]["inputs"]["text"], "new positive")

    def test_state_key_stable(self):
        a = comfybatch.state_key(1, "a chair")
        b = comfybatch.state_key(1, "a chair")
        c = comfybatch.state_key(1, "a lamp")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class TestServer(unittest.TestCase):
    def setUp(self):
        self.server, self.url = start_server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        FakeComfy.prompts = []

    def test_queue_and_history(self):
        wf = comfybatch.patch_workflow(WORKFLOW, {
            "prompt": "p", "negative": "n", "seed": 1, "steps": 2,
            "width": 64, "height": 64})
        prompt_id = comfybatch.queue_prompt(self.url, wf, "client-1")
        self.assertEqual(prompt_id, "p1")
        self.assertEqual(FakeComfy.prompts[0]["client_id"], "client-1")
        entry = comfybatch.wait_history(self.url, prompt_id, timeout=5, poll=0.05)
        self.assertIn("outputs", entry)

    def test_download_images(self):
        entry = {"outputs": {"8": {"images": [
            {"filename": "a.png", "subfolder": "", "type": "output"},
            {"filename": "b.png", "subfolder": "", "type": "output"},
        ]}}}
        with tempfile.TemporaryDirectory() as tmp:
            files = comfybatch.download_images(self.url, entry, tmp, 3)
            self.assertEqual([os.path.basename(f) for f in files],
                             ["3-1.png", "3-2.png"])
            with open(files[0], "rb") as f:
                self.assertTrue(f.read().startswith(b"\x89PNG"))

    def test_bad_url(self):
        with self.assertRaises(comfybatch.ComfyError):
            comfybatch.queue_prompt("http://127.0.0.1:1", WORKFLOW, "c",
                                    timeout=1)


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.old)
        with open("prompts.csv", "w", encoding="utf-8") as f:
            f.write("prompt,negative,seed,steps\nA red chair,blurry,5,8\n")
        with open("workflow_api.json", "w", encoding="utf-8") as f:
            json.dump(WORKFLOW, f)
        self.server, self.url = start_server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        FakeComfy.prompts = []

    def run_main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = comfybatch.main(argv)
        return code, out.getvalue()

    def test_end_to_end(self):
        code, out = self.run_main(["prompts.csv", "--workflow", "workflow_api.json",
                                   "--url", self.url, "--out", "images",
                                   "--state", "state.json", "--poll", "0.05"])
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(os.path.join("images", "0-1.png")))
        self.assertTrue(os.path.exists(os.path.join("images", "0-2.png")))
        self.assertIn("1 done", out)
        self.assertEqual(FakeComfy.prompts[0]["prompt"]["3"]["inputs"]["seed"], 5)

    def test_resume_skips(self):
        self.run_main(["prompts.csv", "--workflow", "workflow_api.json",
                       "--url", self.url, "--out", "images",
                       "--state", "state.json", "--poll", "0.05"])
        code, out = self.run_main(["prompts.csv", "--workflow", "workflow_api.json",
                                   "--url", self.url, "--out", "images",
                                   "--state", "state.json", "--poll", "0.05"])
        self.assertEqual(code, 0)
        self.assertIn("1 skipped", out)

    def test_dry_run_sends_nothing(self):
        code, out = self.run_main(["prompts.csv", "--workflow", "workflow_api.json",
                                   "--url", self.url, "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("A red chair", out)
        self.assertEqual(FakeComfy.prompts, [])

    def test_missing_workflow_exits_2(self):
        code, _ = self.run_main(["prompts.csv"])
        self.assertEqual(code, 2)

    def test_no_args_message(self):
        os.remove("prompts.csv")
        os.remove("workflow_api.json")
        code, out = self.run_main([])
        self.assertEqual(code, 0)
        self.assertIn("Save (API Format)", out)


if __name__ == "__main__":
    unittest.main()
