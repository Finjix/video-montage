import concurrent.futures
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from montage import runtime


class Downloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = b"verified-runtime-resource\n" * 100
        cls.hits = []
        owner = cls

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                owner.hits.append((self.path, self.headers.get("Range")))
                if self.path == "/missing":
                    self.send_error(404); return
                body = b"x" * len(owner.body) if self.path == "/bad" else owner.body
                offset = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
                self.send_response(206 if offset else 200)
                if offset:
                    self.send_header("Content-Range", f"bytes {offset}-{len(body)-1}/{len(body)}")
                self.send_header("Content-Length", str(len(body) - offset))
                self.end_headers()
                self.wfile.write(body[offset:])

            def log_message(self, *args):
                pass

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vm-test-")
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {"VIDEO_MONTAGE_CACHE_DIR": str(self.root), "VIDEO_MONTAGE_OFFLINE": "0"})
        self.env.start()
        self.path = self.root / "files/data.bin"
        self.spec = {"size": len(self.body), "sha256": hashlib.sha256(self.body).hexdigest(), "urls": [self.url + "/good"]}
        self.hits.clear()

    def tearDown(self):
        self.env.stop(); self.temp.cleanup()

    def test_verified_download_and_offline_reuse(self):
        runtime.fetch(self.path, self.spec)
        self.assertEqual(self.path.read_bytes(), self.body)
        with patch.dict(os.environ, {"VIDEO_MONTAGE_OFFLINE": "1"}), patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            self.assertEqual(runtime.fetch(self.path, self.spec), self.path)
        self.assertEqual(len(self.hits), 1)

    def test_resume_uses_range(self):
        self.path.parent.mkdir()
        self.path.with_name("data.bin.partial").write_bytes(self.body[:40])
        runtime.fetch(self.path, self.spec)
        self.assertEqual(self.hits[0][1], "bytes=40-")
        self.assertFalse(self.path.with_name("data.bin.partial").exists())

    def test_source_failure_falls_back(self):
        self.spec["urls"] = [self.url + "/missing", self.url + "/good"]
        runtime.fetch(self.path, self.spec)
        self.assertEqual(self.path.read_bytes(), self.body)
        self.assertEqual(self.hits[-1][0], "/good")

    def test_hash_mismatch_never_published(self):
        self.spec["urls"] = [self.url + "/bad"]
        with self.assertRaisesRegex(runtime.RuntimeFailure, "SHA-256 mismatch"):
            runtime.fetch(self.path, self.spec)
        self.assertFalse(self.path.exists())

    def test_corruption_after_receipt_is_repaired(self):
        runtime.fetch(self.path, self.spec)
        stamp = self.path.stat().st_mtime_ns
        self.path.write_bytes(b"x" * len(self.body))
        # A same-size rewrite can land in the same mtime tick; corruption in the field changes the mtime.
        os.utime(self.path, ns=(stamp + 1_000_000_000, stamp + 1_000_000_000))
        runtime.fetch(self.path, self.spec)
        self.assertEqual(self.path.read_bytes(), self.body)
        self.assertEqual(len(self.hits), 2)

    def test_concurrent_callers_download_once(self):
        with concurrent.futures.ThreadPoolExecutor(4) as executor:
            results = list(executor.map(lambda _: runtime.fetch(self.path, self.spec), range(4)))
        self.assertEqual(len(self.hits), 1)
        self.assertEqual(results, [self.path] * 4)

    def test_offline_missing_is_actionable(self):
        with patch.dict(os.environ, {"VIDEO_MONTAGE_OFFLINE": "1"}):
            with self.assertRaisesRegex(runtime.RuntimeFailure, "retry online"):
                runtime.fetch(self.path, self.spec)
        self.assertFalse(self.hits)

    def test_full_partial_is_verified_and_reused(self):
        self.path.parent.mkdir()
        self.path.with_name("data.bin.partial").write_bytes(self.body)
        runtime.fetch(self.path, self.spec)
        self.assertFalse(self.hits)

    def test_wrong_full_partial_is_restarted(self):
        self.path.parent.mkdir()
        self.path.with_name("data.bin.partial").write_bytes(b"x" * len(self.body))
        runtime.fetch(self.path, self.spec)
        self.assertEqual(self.path.read_bytes(), self.body)
        self.assertEqual(self.hits[0][1], None)

    def test_animation_checks_manifest_before_network(self):
        with self.assertRaisesRegex(runtime.RuntimeFailure, "Unregistered"):
            runtime.animation("../unknown.npz", "bad")
        self.assertFalse(self.hits)

    def test_status_has_no_filesystem_or_network_side_effects(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            info = runtime.status("base")
        self.assertEqual(info["missing"], [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_readonly_validation_does_not_create_receipt(self):
        self.path.parent.mkdir()
        self.path.write_bytes(self.body)
        self.assertTrue(runtime.valid(self.path, self.spec, remember=False))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_asr_never_installs_and_names_requirements(self):
        with patch.object(runtime, "missing_packages", side_effect=lambda f: ["lumos-api"] if f == "asr" else []), \
                patch("subprocess.run", side_effect=AssertionError):
            with self.assertRaisesRegex(runtime.RuntimeFailure, "requirements.txt"):
                runtime.ensure("asr")

    def test_media_packages_come_from_requirements(self):
        with patch("subprocess.run", side_effect=AssertionError),                 patch("importlib.util.find_spec", return_value=None):
            with self.assertRaisesRegex(runtime.RuntimeFailure, "requirements.txt"):
                runtime.ensure("packaging")

    def test_ffmpeg_comes_from_path(self):
        with patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(runtime.RuntimeFailure, "PATH"):
                runtime.binary("ffmpeg")
        with patch("shutil.which", return_value=r"C:\FFmpeg\bin\ffmpeg.exe"):
            self.assertEqual(runtime.binary("ffmpeg"), Path(r"C:\FFmpeg\bin\ffmpeg.exe"))


class Boundaries(unittest.TestCase):
    def test_cache_defaults_to_repo_directory(self):
        with patch.dict(os.environ, {"VIDEO_MONTAGE_CACHE_DIR": ""}):
            self.assertEqual(runtime.cache(), (runtime.ROOT / "runtime-cache").resolve())

    def test_cache_can_be_overridden(self):
        with patch.dict(os.environ, {"VIDEO_MONTAGE_CACHE_DIR": str(runtime.ROOT / "cache")}):
            self.assertEqual(runtime.cache(), (runtime.ROOT / "cache").resolve())

    def test_base_ensure_never_installs(self):
        with patch("subprocess.run", side_effect=AssertionError):
            runtime.ensure("base")

    def test_plan_and_cli_import_without_optional_modules(self):
        code = '''import sys
class Deny:
 def find_spec(self, fullname, *args):
  if fullname.split('.')[0] in ('numpy','PIL','cv2','lumos_api'):
   raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from montage import plan, cli
assert plan.MIN_FRAMES == 1020
'''
        result = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": str(runtime.ROOT)}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_lazy_binary_import_does_not_download(self):
        with patch.object(runtime, "binary", side_effect=AssertionError):
            tool = runtime.Executable("ffmpeg")
            self.assertEqual(tool.name, "ffmpeg")

    def test_runtime_error_uses_exit_three(self):
        from montage import cli
        with patch.object(sys, "argv", ["montage", "prepare", "--job-dir", "unused"]), patch.object(runtime, "ensure", side_effect=runtime.RuntimeFailure("test failure")):
            with self.assertRaises(SystemExit) as outcome:
                cli.main()
        self.assertEqual(outcome.exception.code, 3)

    def test_python_m_montage_entry_point(self):
        result = subprocess.run([sys.executable, "-B", "-m", "montage", "--help"], cwd=runtime.ROOT,
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("python -m montage", result.stdout)

    def test_repo_files_present(self):
        from montage.verify_runtime import verify
        report = verify("base")
        self.assertFalse([f for f in report["failures"] if f.startswith(("missing repo file", "unregistered"))], report)
