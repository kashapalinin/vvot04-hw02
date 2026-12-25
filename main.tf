locals {
  name  = "${var.prefix}-notes"
  table = "${local.name}-jobs"
  roles = {
    "deploy-queue"  = ["deploy", "ymq.admin"]
    "web-send"      = ["web", "ymq.writer"]
    "worker-send"   = ["worker", "ymq.writer"]
    "trigger-read"  = ["trigger", "ymq.reader"]
    "worker-speech" = ["worker", "ai.speechkit-stt.user"]
    "worker-gpt"    = ["worker", "ai.languageModels.user"]
  }
}
resource "yandex_iam_service_account" "sa" {
  for_each = toset(["deploy", "web", "trigger", "worker"])
  name     = "${local.name}-${each.key}"
}

resource "yandex_resourcemanager_folder_iam_member" "access" {
  for_each  = local.roles
  folder_id = var.folder_id
  role      = each.value[1]
  member    = "serviceAccount:${yandex_iam_service_account.sa[each.value[0]].id}"
}

resource "yandex_iam_service_account_static_access_key" "queue" {
  service_account_id = yandex_iam_service_account.sa["deploy"].id
  description        = "${local.name}-terraform"
  depends_on         = [yandex_resourcemanager_folder_iam_member.access["deploy-queue"]]
}

resource "yandex_message_queue" "jobs" {
  name                       = "${local.name}-queue"
  visibility_timeout_seconds = 610
  message_retention_seconds  = 86400
  access_key                 = sensitive(yandex_iam_service_account_static_access_key.queue.access_key)
  secret_key                 = yandex_iam_service_account_static_access_key.queue.secret_key
}

resource "yandex_ydb_database_serverless" "db" {
  name                = "${local.name}-db"
  deletion_protection = false
  serverless_database {
    enable_throttling_rcu_limit = true
    throttling_rcu_limit        = 50
    storage_size_limit          = 1
  }
}

resource "yandex_ydb_database_iam_member" "jobs" {
  for_each    = toset(["web", "worker"])
  database_id = yandex_ydb_database_serverless.db.id
  member      = "serviceAccount:${yandex_iam_service_account.sa[each.key].id}"
  role        = "ydb.editor"
}

resource "terraform_data" "table" {
  triggers_replace = {
    YDB_ENDPOINT = yandex_ydb_database_serverless.db.document_api_endpoint
    TABLE_NAME   = local.table
  }
  provisioner "local-exec" {
    command     = "python3 scripts/table.py create"
    environment = self.triggers_replace
  }
  provisioner "local-exec" {
    when        = destroy
    command     = "python3 scripts/table.py delete"
    environment = self.triggers_replace
  }
}

resource "yandex_storage_bucket" "files" {
  bucket        = "${local.name}-${var.folder_id}"
  folder_id     = var.folder_id
  force_destroy = true
  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }
  lifecycle_rule {
    id      = "${local.name}-temporary"
    enabled = true
    filter { prefix = "tmp/" }
    expiration {
      days = 1
    }
  }
}

resource "yandex_storage_bucket_iam_binding" "files" {
  for_each = { web = "storage.viewer", worker = "storage.editor" }
  bucket   = yandex_storage_bucket.files.id
  role     = each.value
  members  = ["serviceAccount:${yandex_iam_service_account.sa[each.key].id}"]
}

resource "yandex_container_registry" "registry" {
  name = "${local.name}-registry"
}

resource "yandex_container_registry_iam_binding" "pull" {
  registry_id = yandex_container_registry.registry.id
  role        = "container-registry.images.puller"
  members     = [for name in ["web", "worker"] : "serviceAccount:${yandex_iam_service_account.sa[name].id}"]
}
