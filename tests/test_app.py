import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader

from app import lecture, pdf, server, worker


class WebTest(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()

    @patch.object(server, "jobs")
    def test_blank(self, jobs):
        for title, link in [("Лекция", "  "), ("", "value")]:
            self.assertEqual(self.client.post("/", data={"title": title, "url": link}).status_code, 400)
        jobs.insert.assert_not_called()

    @patch.object(server, "enqueue")
    @patch.object(server, "jobs")
    def test_async(self, jobs, enqueue):
        response = self.client.post("/", data={"title": " <Тест>", "url": "invalid-url"})
        job = jobs.insert.call_args.args[0]
        self.assertEqual(job["status"], "queued")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/jobs#" + job["id"])
        enqueue.assert_called_once_with(job)
        jobs.all.return_value = [job]
        html = self.client.get("/jobs").get_data(as_text=True)
        self.assertIn("&lt;Тест&gt;", html)
        self.assertNotIn("/pdf/", html)
        self.assertNotIn('href="invalid-url"', html)

    @patch.object(server, "files")
    @patch.object(server, "jobs")
    def test_download(self, jobs, files):
        key = "102ad81f-7693-4f5c-b3e6-d98a8910c429"
        for job in (None, {"status": "error"}, {"status": "working"}):
            jobs.get.return_value = job
            self.assertEqual(self.client.get("/pdf/" + key).status_code, 404)
        files.get.assert_not_called()
        jobs.get.return_value = {"status": "done"}
        files.get.return_value = b"%PDF-1.4"
        response = self.client.get("/pdf/" + key)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        files.get.assert_called_once_with(f"pdf/{key}.pdf")
        self.assertEqual(self.client.post("/run").status_code, 404)


class PipelineTest(unittest.TestCase):
    def test_reject_unsafe_urls(self):
        for url in ["invalid-url", "https://disk.yandex.ru.evil.com/i/x", "http://127.0.0.1/i/x",
                    "https://disk.yandex.ru@localhost/d/test", "https://[bad", "javascript:alert(1)"]:
            with self.assertRaisesRegex(lecture.Problem, "Некорректная"):
                lecture.download(url, None)
        self.assertTrue(lecture.is_disk_url("https://disk.yandex.ru/i/LoHHu2r12b1N3w"))

    def test_final_refinement(self):
        def alt(text):
            return {"alternatives": [{"text": text}]}
        events = [{"partial": alt("сло")}, {"final": alt("слово")},
                  {"finalRefinement": {"finalIndex": "0", "normalizedText": alt("Слово.")}},
                  {"final": alt("Второе.")}]
        self.assertEqual("Слово. Второе.", lecture.transcript(
            [json.dumps({"result": x}) for x in events]))

    def test_split(self):
        text = "Сначала определение. Затем вывод. " * 1500
        parts = list(lecture.parts(text))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 12000 for part in parts))
        self.assertEqual(" ".join(text.split()), " ".join(" ".join(parts).split()))
        self.assertEqual("".join(lecture.parts("x"*25000)), "x"*25000)

    def test_pdf(self):
        document = pdf.render("ВвОТ: Лекция № 1", "## Тема\nТекст с & и <скобками>.\n" * 50)
        pages = PdfReader(BytesIO(document)).pages
        self.assertGreater(len(pages), 1)
        text = pages[0].extract_text()
        self.assertIn("ВвОТ: Лекция № 1", text)
        self.assertIn("Текст с & и <скобками>.", text)

    @patch.object(worker, "jobs")
    def test_redelivery(self, jobs):
        for state, rev in [("working", "2"), ("done", "1"), ("error", "1")]:
            jobs.get.return_value = {"revision": rev, "status": state}
            worker.process({"id": "test", "revision": "1"})
        jobs.update.assert_not_called()

    @patch.object(worker, "later")
    @patch.object(lecture, "ready", return_value=False)
    @patch.object(lecture, "read_text")
    def test_wait(self, read, ready, later):
        job = {"operations": '["abc"]'}
        worker.speech(job, "tmp/id/")
        read.assert_not_called()
        later.assert_called_once_with(job, "speech", 12)

    @patch.object(worker, "finish")
    @patch.object(worker, "jobs")
    @patch.object(worker, "enqueue")
    @patch.object(worker, "age", return_value=80)
    def test_recover(self, age, enqueue, jobs, finish):
        item = {"status": "queued", "busy": "0", "due": "0"}
        jobs.all.return_value = [item]
        worker.maintain()
        enqueue.assert_called_once_with(item)
        age.return_value = 800
        worker.maintain()
        finish.assert_called_once()

    @patch.object(lecture, "SEGMENT_SECONDS", 2)
    def test_ffmpeg(self):
        import subprocess
        import imageio_ffmpeg
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "sample.mp4"
            ff = imageio_ffmpeg.get_ffmpeg_exe()
            subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=600:duration=5",
                            "-ac", "2", "-c:a", "aac", str(src)], check=True)
            parts = lecture.audio_segments(src)
            self.assertEqual(len(parts), 3)
            for part in parts:
                result = subprocess.run([ff, "-i", str(part)], capture_output=True)
                self.assertIn(b"Audio: opus", result.stderr)
                self.assertIn(b"mono", result.stderr)


if __name__ == "__main__":
    unittest.main()
