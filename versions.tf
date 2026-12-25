terraform {
  required_version = ">= 1.5.0"
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "0.250.0"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
}

variable "cloud_id" {
  type = string
}

variable "folder_id" {
  type = string
}

variable "prefix" {
  type    = string
  default = "vvot04"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,15}[a-z0-9]$", var.prefix))
    error_message = "Введите префикс длиной от 2 до 17 знаков, например vvot04."
  }
}
