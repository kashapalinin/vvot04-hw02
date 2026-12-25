import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone, timedelta
from io import BytesIO

from flask import Flask, abort, redirect, render_template, request, send_file

from .cloud import Jobs, Storage, enqueue
from .lecture import is_disk_url

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
jobs = Jobs()
files = Storage()
STATUS = {"queued": "В очереди", "working": "В обработке", "done": "Успешно завершено", "error": "Ошибка"}


@app.after_request
def secure(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.template_filter("msk")
def msk(value):
    return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=3))).strftime("%d.%m.%Y · %H:%M")


if os.getenv("ROLE") == "worker":
    from .worker import maintain, process

    @app.post("/run")
    def run():
        for event in request.get_json(force=True)["messages"]:
            process(json.loads(event["details"]["message"]["body"]))
        return "", 200

    @app.post("/maintenance")
    def maintenance():
        maintain()
        return "", 200
else:
    @app.route("/", methods=["GET", "POST"])
    def home():
        if request.method == "GET":
            return render_template("index.html")
        title = request.form.get("title", "").strip()
        url = request.form.get("url", "").strip()
        if not title or not url:
            return render_template("index.html", title=title, url=url,
                                   error="Заполните оба обязательных поля."), 400
        job = {"id": str(uuid.uuid4()), "title": title, "url": url,
               "created": datetime.now(timezone.utc).isoformat(), "status": "queued",
               "stage": "prepare", "revision": "0", "due": str(time.time()), "busy": "0"}
        if not jobs.insert(job):
            abort(503)
        try:
            enqueue(job)
        except Exception as exc:
            logging.warning("deferred enqueue job=%s exception=%s", job["id"], type(exc).__name__)
        return redirect("/jobs#" + job["id"], code=303)

    @app.get("/jobs")
    def listing():
        return render_template("jobs.html", jobs=jobs.all(), statuses=STATUS, is_disk_url=is_disk_url)

    @app.get("/pdf/<uuid:job_id>")
    def download(job_id):
        job = jobs.get(str(job_id))
        if not job or job["status"] != "done":
            abort(404)
        return send_file(BytesIO(files.get(f"pdf/{job_id}.pdf")), mimetype="application/pdf",
                         as_attachment=True, download_name=f"lecture-{job_id}.pdf")
