"""Small adapters for YDB Document API, Object Storage and Message Queue."""
import json
import os
import time
from functools import lru_cache

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def client():
    session = requests.Session()
    retry = Retry(total=2, backoff_factor=0.6, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods={"GET", "PUT", "DELETE"}, respect_retry_after_header=False)
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


@lru_cache(maxsize=2)
def token(period):
    response = requests.get(
        "http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"}, timeout=4)
    response.raise_for_status()
    return response.json()["access_token"]


def auth():
    return {"Authorization": "Bearer " + token(int(time.time() // 300))}


def encode(record):
    return {key: {"S": str(value)} for key, value in record.items()}


def decode(item):
    return {key: value["S"] for key, value in item.items()}


class Jobs:
    def call(self, operation, **payload):
        for attempt in range(3):
            response = requests.post(os.environ["YDB_ENDPOINT"], timeout=8,
                headers={**auth(), "Content-Type": "application/x-amz-json-1.0",
                         "X-Amz-Target": "DynamoDB_20120810." + operation},
                json={"TableName": os.environ["TABLE_NAME"], **payload})
            if response.ok:
                return response.json()
            if "ConditionalCheckFailedException" in response.text:
                return None
            if response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                response.raise_for_status()
            time.sleep(attempt + 1)

    def get(self, job_id):
        result = self.call("GetItem", Key=encode({"id": job_id}), ConsistentRead=True)
        return decode(result["Item"]) if "Item" in result else None

    def all(self):
        rows, options = [], {}
        while True:
            page = self.call("Scan", **options)
            rows.extend(decode(item) for item in page["Items"])
            if not page.get("LastEvaluatedKey"):
                return sorted(rows, key=lambda row: row["created"], reverse=True)
            options["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def insert(self, job):
        return self.call("PutItem", Item=encode(job),
                         ConditionExpression="attribute_not_exists(id)") is not None

    def update(self, job, **changes):
        # A stale delivery must never overwrite a later stage or a terminal status.
        new = {**job, **changes, "revision": str(int(job["revision"]) + 1)}
        result = self.call("PutItem", Item=encode(new),
                           ConditionExpression="#rev = :old",
                           ExpressionAttributeNames={"#rev": "revision"},
                           ExpressionAttributeValues=encode({":old": job["revision"]}))
        if result is None:
            return False
        job.update(new)
        return True


def object_url(key):
    return f"https://storage.yandexcloud.net/{os.environ['BUCKET']}/{key}"


class Storage:
    def put(self, key, data, mime):
        with client() as http:
            response = http.put(object_url(key), data=data, timeout=(6, 90),
                                headers={**auth(), "Content-Type": mime})
            response.raise_for_status()

    def get(self, key):
        with client() as http:
            response = http.get(object_url(key), headers=auth(), timeout=20)
            response.raise_for_status()
            return response.content

    def delete(self, key):
        with client() as http:
            response = http.delete(object_url(key), headers=auth(), timeout=8)
            if response.status_code != 404:
                response.raise_for_status()


def enqueue(job, delay=0):
    # Only an ID and revision enter the queue. No video, URLs or transcript.
    body = json.dumps({"id": job["id"], "revision": job["revision"]})
    queue = os.environ["QUEUE_URL"]
    response = requests.post(queue, headers={"X-YaCloud-SubjectToken": token(int(time.time() // 300))},
                             data={"Action": "SendMessage", "QueueUrl": queue,
                                   "MessageBody": body, "DelaySeconds": delay}, timeout=6)
    response.raise_for_status()
