"""One bounded stage per delivery. YDB owns the state, YMQ schedules work."""
import json
import logging
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import requests

from . import lecture, pdf
from .cloud import Jobs, Storage, auth, client, enqueue, object_url

jobs = Jobs()
files = Storage()
TERMINAL = {"done", "error"}
DEADLINE = 13 * 60


def age(job):
    return time.time() - datetime.fromisoformat(job["created"]).timestamp()


def cleanup(job):
    # List only this job's namespace. Retrying DELETE on a missing object is safe.
    prefix = f"tmp/{job['id']}/"
    with client() as http:
        while True:
            response = http.get(object_url(""), params={"prefix": prefix}, headers=auth(), timeout=12)
            response.raise_for_status()
            root = ElementTree.fromstring(response.content)
            keys = [e.text for e in root.findall(".//{*}Key") if e.text.startswith(prefix)]
            for key in keys:
                files.delete(key)
            if root.findtext("{*}IsTruncated") != "true" or not keys:
                break
    jobs.update(job, cleaned="yes")


def finish(job, error=None):
    if jobs.update(job, status="error" if error else "done", error=error or "",
                   stage="finished", operations="[]", busy="0", cleaned="no"):
        cleanup(job)


def later(job, stage, delay=0, **changes):
    if stage != job["stage"]:
        changes["retries"] = "0"
    if jobs.update(job, stage=stage, busy="0", due=str(time.time() + delay), **changes):
        enqueue(job, delay)


def prepare(job, prefix):
    with tempfile.TemporaryDirectory(dir=os.getenv("WORK_DIR")) as folder:
        source = Path(folder) / "lecture.mp4"
        lecture.download(job["url"], source)
        with source.open("rb") as stream:
            files.put(prefix + "source.mp4", stream, "video/mp4")
        audio = lecture.audio_segments(source)
        operations = []
        for index, path in enumerate(audio):
            key = prefix + f"{index}.ogg"
            with path.open("rb") as stream:
                files.put(key, stream, "audio/ogg")
            operations.append(lecture.recognize(key))
        files.delete(prefix + "source.mp4")
    later(job, "speech", 8, operations=json.dumps(operations))


def speech(job, prefix):
    operations = json.loads(job["operations"])
    if not all(lecture.ready(op) for op in operations):
        later(job, "speech", 12)
        return
    text = " ".join(lecture.read_text(op) for op in operations).strip()
    if not text:
        raise lecture.Problem("В записи не обнаружено разборчивой речи.")
    files.put(prefix + "text", text.encode(), "text/plain; charset=utf-8")
    later(job, "notes", cursor="0", operations="[]")


def notes(job, prefix):
    chunks = list(lecture.parts(files.get(prefix + "text").decode()))
    if len(chunks) == 1:
        text = chunks[0]
    else:
        cursor = int(job["cursor"])
        # Bound the number of model calls even for a very long transcript.
        for index in range(cursor, min(cursor + 3, len(chunks))):
            abstract = lecture.summarize(chunks[index], intermediate=True)
            files.put(prefix + f"short-{index}", abstract.encode(), "text/plain; charset=utf-8")
        if cursor + 3 < len(chunks):
            later(job, "notes", cursor=str(cursor + 3))
            return
        text = "\n".join(files.get(prefix + f"short-{i}").decode() for i in range(len(chunks)))
        if len(text) > 12000:
            if len(text) >= sum(map(len, chunks)):
                raise lecture.Problem("Не удалось сократить текст лекции до размера контекста модели.")
            files.put(prefix + "text", text.encode(), "text/plain; charset=utf-8")
            later(job, "notes", cursor="0")
            return
    result = lecture.summarize(text)
    if age(job) >= DEADLINE:
        raise lecture.Problem("Превышено время обработки лекции. Попробуйте ещё раз.")
    content = pdf.render(job["title"], result)
    files.put(f"pdf/{job['id']}.pdf", content, "application/pdf")
    finish(job)


STAGES = {"prepare": prepare, "speech": speech, "notes": notes}
FAILURE = {
    "prepare": "Не удалось загрузить видео, извлечь звук или запустить распознавание.",
    "speech": "Не удалось получить расшифровку из SpeechKit.",
    "notes": "Не удалось сформировать конспект или сохранить PDF.",
}


def process(message):
    job = jobs.get(message["id"])
    if not job or job["status"] in TERMINAL or job["revision"] != message["revision"]:
        return
    if age(job) >= DEADLINE:
        finish(job, "Превышено время обработки лекции. Попробуйте ещё раз.")
        return
    if not jobs.update(job, status="working", busy=str(time.time())):
        return
    try:
        STAGES[job["stage"]](job, f"tmp/{job['id']}/")
    except lecture.Problem as error:
        finish(job, str(error))
    except Exception as error:
        # Never log IAM headers, user data or signed Disk URLs.
        response = getattr(error, "response", None)
        code = response.status_code if response is not None else "-"
        logging.error("job=%s stage=%s exception=%s http=%s", job["id"], job["stage"],
                      type(error).__name__, code)
        if job["status"] in TERMINAL or job["busy"] == "0":
            # The maintenance timer recovers failed cleanup or queue delivery.
            return
        transient = isinstance(error, (requests.Timeout, requests.ConnectionError)) or code in (429, 500, 502, 503, 504)
        if transient and int(job.get("retries", 0)) < 2:
            later(job, job["stage"], 12, retries=str(int(job.get("retries", 0)) + 1))
        else:
            finish(job, FAILURE[job["stage"]])


def maintain():
    for job in jobs.all():
        try:
            if job["status"] in TERMINAL:
                if job.get("cleaned") != "yes":
                    cleanup(job)
            elif age(job) >= DEADLINE:
                finish(job, "Превышено время обработки лекции. Попробуйте ещё раз.")
            elif float(job["busy"]):
                # Hard kill of a container, including at the 600 s limit.
                if time.time() - float(job["busy"]) > 610:
                    finish(job, "Прервано выполнение этапа обработки лекции.")
            elif time.time() - float(job["due"]) > 50:
                enqueue(job)
        except Exception as error:
            logging.error("maintenance job=%s exception=%s", job["id"], type(error).__name__)
