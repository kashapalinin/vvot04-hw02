"""Publish an amd64 image. Remove only this app's images when destroying its registry."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TOKEN = os.environ["YC_TOKEN"]
REPO = os.environ["REPOSITORY"]
API = "https://container-registry.api.cloud.yandex.net/container-registry/v1/images"


def api(url, method="GET"):
    req = Request(url, method=method, headers={"Authorization": f"Bearer {TOKEN}"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def push():
    image = f"cr.yandex/{REPO}:{os.environ['TAG']}"
    subprocess.run(["docker", "build", "--platform=linux/amd64", "--provenance=false", "-t", image, "."], check=True)
    # Isolate registry credentials without changing the user's Docker login.
    socket = subprocess.check_output(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True).strip()
    with tempfile.TemporaryDirectory() as directory:
        auth = base64.b64encode(("iam:" + TOKEN).encode()).decode()
        config = Path(directory) / "config.json"
        config.write_text(json.dumps({"auths": {"cr.yandex": {"auth": auth}}}))
        env = dict(os.environ, DOCKER_CONFIG=directory, DOCKER_HOST=os.getenv("DOCKER_HOST", socket))
        env.pop("DOCKER_CONTEXT", None)
        for attempt in range(3):
            if subprocess.run(["docker", "push", image], env=env).returncode == 0:
                return
            time.sleep(4)
        raise RuntimeError("Docker push failed")


def clean():
    url = API + "?" + urlencode({"repositoryName": REPO})
    for _ in range(100):
        images = api(url).get("images", [])
        if not images:
            return
        for image in images:
            if image["name"] != REPO:
                raise RuntimeError("Unexpected repository")
            operation = api(API + "/" + image["id"], "DELETE")
            for _ in range(60):
                if operation.get("done"):
                    if operation.get("error"):
                        raise RuntimeError(operation["error"])
                    break
                time.sleep(2)
                operation = api("https://operation.api.cloud.yandex.net/operations/" + operation["id"])
    raise TimeoutError("Unable to clean registry")


if __name__ == "__main__":
    {"push": push, "clean": clean}[sys.argv[1]]()
