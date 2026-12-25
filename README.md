# Генератор конспектов лекций

Приложение готовит PDF по публичной ссылке на MP4 с Яндекс Диска. Список задач и конспекты видны всем посетителям.

## Сборка

Запустите Docker с BuildKit. Из корня проекта можно проверить сборку без доступа к облаку.

```bash
docker build --platform=linux/amd64 --provenance=false .
```

## Развёртывание

Нужны Docker, Terraform 1.5+, Python 3.10+, настроенный Yandex Cloud CLI и права на создание ресурсов и назначение ролей. Terraform сам собирает образ.

Команды выполняйте из корня проекта. Проверьте каталог в профиле yc и замените vvot04 на свой префикс.

```bash
docker info --format '{{.ServerVersion}}'
yc resource-manager folder get "$(yc config get folder-id)"
export TF_VAR_cloud_id="$(yc config get cloud-id)"
export TF_VAR_folder_id="$(yc config get folder-id)"
export TF_VAR_prefix=vvot04
export YC_TOKEN="$(yc iam create-token)"
terraform init
terraform validate
terraform plan
```

Если провайдер не загружается, настройте зеркало Terraform от Yandex Cloud.

Проверьте план. В том же терминале запустите развёртывание и подтвердите его словом yes. После завершения команда выведет адрес сайта.

```bash
terraform apply
terraform output -raw url
```

На сайте укажите название и ссылку на MP4 до 3 ГиБ. Отправьте форму и обновите список задач после обработки, чтобы скачать PDF.

## Удаление

Сохраните нужные PDF. Из той же папки выполните команду и подтвердите удаление словом yes. Если токен истёк, повторите команду его получения.

```bash
terraform destroy
```

Файл состояния Terraform и его резервные копии содержат ключ доступа. Не публикуйте их.

## Сервисы Yandex Cloud

Serverless Containers, Container Registry, Message Queue, триггеры Cloud Functions, Managed Service for YDB, Object Storage, SpeechKit, AI Studio (YandexGPT), IAM, Resource Manager.
