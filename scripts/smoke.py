"""Integration suite. Uses two billable, public Disk videos unless --negative-only is set."""
import argparse
import os
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from uuid import UUID
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

FIRST = "https://disk.yandex.ru/i/LoHHu2r12b1N3w"
SECOND = "https://disk.yandex.ru/i/kZ--8QpgeZBoGQ"
MISSING = "https://disk.yandex.ru/i/e51d1rIbyiU9sw"
STATUS = {"queued": "В очереди", "working": "В обработке", "done": "Успешно завершено", "error": "Ошибка"}


def listing(base):
    response = requests.get(base + "/jobs", timeout=30)
    response.raise_for_status()
    rows = BeautifulSoup(response.content, "html.parser").select("article")
    dates = [row.time["datetime"] for row in rows]
    assert dates == sorted(dates, reverse=True)
    records = {}
    for row in rows:
        key = str(UUID(row["id"]))
        state = row["data-status"]
        assert row.select_one(".badge").get_text(strip=True) == STATUS[state]
        assert bool(row.select_one(".pdf")) == (state == "done")
        assert bool(row.select_one("[role=alert]")) == (state == "error")
        records[key] = (state, row)
    assert len(records) == len(rows)
    return records


def submit(base, title, url):
    response = requests.post(base + "/", data={"title": title, "url": url}, allow_redirects=False, timeout=30)
    assert response.status_code == 303, response.status_code
    location = response.headers["Location"]
    assert location.split("#")[0].endswith("/jobs"), location
    key = str(UUID(location.split("#")[1]))
    state, row = listing(base)[key]
    assert row.h2.get_text() == title and row.select_one(".source").get_text() == url
    assert abs(datetime.fromisoformat(row.time["datetime"]).timestamp() - time.time()) < 60
    print(key, title, STATUS[state], flush=True)
    return key


def verify_files(bucket, ids, successful):
    root = f"https://storage.yandexcloud.net/{bucket}/"
    assert requests.get(root, timeout=15).status_code in (401, 403)
    for key in successful:
        assert requests.get(root + "pdf/" + key + ".pdf", timeout=15).status_code in (401, 403)
    print("Бакет закрыт для анонимного доступа.")
    if not os.environ.get("YC_TOKEN"):
        print("Проверка удаления временных объектов пропущена без YC_TOKEN.")
        return
    for _ in range(18):
        response = requests.get(root, headers={"Authorization": "Bearer " + os.environ["YC_TOKEN"]}, timeout=15)
        response.raise_for_status()
        keys = [item.text for item in ElementTree.fromstring(response.content).findall(".//{*}Key")]
        if not any(k.startswith(f"tmp/{job}/") for job in ids for k in keys):
            assert all(f"pdf/{job}.pdf" in keys for job in successful)
            print("FR17–18. Временные файлы удалены, все готовые PDF сохранены.")
            return
        time.sleep(5)
    raise AssertionError("Остались временные файлы")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--first", default=FIRST)
    parser.add_argument("--second", default=SECOND)
    parser.add_argument("--missing", default=MISSING)
    parser.add_argument("--negative-only", action="store_true")
    parser.add_argument("--bucket")
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    base = args.url.rstrip("/")
    start = time.monotonic()
    assert requests.get(base + "/", timeout=30).ok
    previous = set(listing(base))
    for title, url in [("Пример", " "), ("", args.first)]:
        response = requests.post(base + "/", data={"title": title, "url": url}, timeout=20)
        assert response.status_code == 400 and "Заполните" in response.content.decode()
    assert previous == set(listing(base))
    print("TC-NEG-02. Оба отказа без записи в базу.", flush=True)
    expected, positive = {}, {}
    if not args.negative_only:
        for title, url in [("ВвОТ: Лекция № 1", args.first), ("Экспорт видео и Media Encoder", args.second)]:
            key = submit(base, title, url)
            positive[key] = (title, url)
            expected[key] = "done"
        both = listing(base)
        assert all(both[key][0] in ("queued", "working") for key in positive)
        print("TC-POS-01, 04, 06. Обе задачи в работе.", flush=True)
    negative = {}
    for title, url, phrase in [("Проверка ссылки", "invalid-url", "некоррект"),
                               ("Закрытый доступ", args.missing, "недоступен"),
                               ("Проверка формата", "https://disk.yandex.ru/i/lRRjz0p3ihkZXg", "MP4")]:
        key = submit(base, title, url)
        negative[key] = phrase
        expected[key] = "error"
        assert requests.get(f"{base}/pdf/{key}", timeout=15).status_code == 404
    first = listing(base)
    assert set(first) == previous | set(expected)
    last = None
    while time.monotonic() - start < 900:
        results = listing(base)
        now = {key: results[key][0] for key in expected}
        if now != last:
            print(round(time.monotonic()-start), "с", *now.values(), flush=True)
            last = now
        for key in expected:
            assert first[key][1].time == results[key][1].time
            assert first[key][1].h2 == results[key][1].h2
            assert first[key][1].select_one(".source") == results[key][1].select_one(".source")
        if all(status in ("done", "error") for status in now.values()):
            break
        time.sleep(5)
    else:
        raise TimeoutError("Не все задачи завершены за 15 минут.")
    for key, state in expected.items():
        result, row = results[key]
        assert result == state, row.get_text(" ", strip=True)
        if key in negative:
            assert negative[key].lower() in row.select_one("[role=alert]").get_text().lower()
        else:
            link = row.select_one(".pdf")["href"]
            assert link == "/pdf/" + key
            response = requests.get(base + link, timeout=25)
            response.raise_for_status()
            assert response.headers["Content-Type"].startswith("application/pdf")
            assert ".pdf" in response.headers["Content-Disposition"]
            doc = PdfReader(BytesIO(response.content))
            text = " ".join(page.extract_text() for page in doc.pages)
            assert positive[key][0] in text and len(text) > 100
            print("PDF", key, len(doc.pages), "стр.", len(text), "символов.")
            if args.save:
                args.save.mkdir(exist_ok=True, parents=True)
                (args.save / (key + ".pdf")).write_bytes(response.content)
    print("TC-NEG-01, 03 и проверка MIME пройдены.")
    if positive:
        print("TC-POS-02, 03, 05. Проверены список, обновление, метаданные и PDF.")
    if args.bucket:
        verify_files(args.bucket, expected, positive)


if __name__ == "__main__":
    main()
