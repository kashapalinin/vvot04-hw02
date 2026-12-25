locals {
  sources = concat(["Dockerfile", ".dockerignore"], [
    for path in sort(tolist(fileset(path.module, "app/**/*.{py,txt,ttf,css,html}"))) : path if !strcontains(path, "__pycache__")
  ])
  tag  = substr(sha256(join("", [for f in local.sources : filesha256(f)])), 0, 20)
  repo = "${yandex_container_registry.registry.id}/${local.name}-app"
}

resource "terraform_data" "cleanup" {
  triggers_replace = local.repo
  provisioner "local-exec" {
    when        = destroy
    command     = "python3 scripts/image.py clean"
    environment = { REPOSITORY = self.triggers_replace }
  }
}

resource "terraform_data" "image" {
  triggers_replace = {
    REPOSITORY = terraform_data.cleanup.triggers_replace
    TAG        = local.tag
  }
  provisioner "local-exec" {
    command     = "python3 scripts/image.py push"
    environment = self.triggers_replace
  }
}

resource "yandex_serverless_container" "app" {
  for_each           = toset(["web", "worker"])
  name               = "${local.name}-${each.key}"
  cores              = 1
  memory             = each.key == "web" ? 512 : 2048
  core_fraction      = 100
  execution_timeout  = each.key == "web" ? "30s" : "600s"
  concurrency        = each.key == "web" ? 4 : 1
  service_account_id = yandex_iam_service_account.sa[each.key].id
  metadata_options { gce_http_endpoint = 1 }
  image {
    url = "cr.yandex/${local.repo}:${terraform_data.image.triggers_replace.TAG}"
    environment = merge(terraform_data.table.triggers_replace, {
      ROLE      = each.key
      BUCKET    = yandex_storage_bucket.files.id
      FOLDER_ID = var.folder_id
      QUEUE_URL = yandex_message_queue.jobs.id
    }, each.key == "worker" ? { WORK_DIR = "/work" } : {})
  }
  dynamic "mounts" {
    for_each = each.key == "worker" ? [1] : []
    content {
      mode             = "rw"
      mount_point_path = "/work"
      ephemeral_disk { size_gb = 5 }
    }
  }
  depends_on = [
    yandex_container_registry_iam_binding.pull,
    yandex_ydb_database_iam_member.jobs,
    yandex_storage_bucket_iam_binding.files,
    yandex_resourcemanager_folder_iam_member.access,
  ]
}

resource "yandex_serverless_container_iam_member" "invoke" {
  for_each     = toset(["web", "worker"])
  container_id = yandex_serverless_container.app[each.key].id
  role         = "serverless.containers.invoker"
  member       = each.key == "web" ? "system:allUsers" : "serviceAccount:${yandex_iam_service_account.sa["trigger"].id}"
}

resource "yandex_function_trigger" "queue" {
  name = "${local.name}-dispatch"
  message_queue {
    queue_id           = yandex_message_queue.jobs.arn
    service_account_id = yandex_iam_service_account.sa["trigger"].id
    batch_size         = "1"
    batch_cutoff       = "0"
    visibility_timeout = "610"
  }
  container {
    id                 = yandex_serverless_container.app["worker"].id
    path               = "/run"
    service_account_id = yandex_iam_service_account.sa["trigger"].id
  }
  depends_on = [yandex_serverless_container_iam_member.invoke]
}

resource "yandex_function_trigger" "timer" {
  name = "${local.name}-maintenance"
  timer { cron_expression = "* * * * ? *" }
  container {
    id                 = yandex_serverless_container.app["worker"].id
    path               = "/maintenance"
    service_account_id = yandex_iam_service_account.sa["trigger"].id
  }
  depends_on = [yandex_serverless_container_iam_member.invoke]
}

output "url" {
  value = trimsuffix(yandex_serverless_container.app["web"].url, "/")
}

output "bucket" {
  value = yandex_storage_bucket.files.id
}
