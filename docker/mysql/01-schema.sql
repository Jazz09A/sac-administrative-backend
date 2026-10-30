-- Esquema de la fuente externa de fiscales (MySQL).
-- Derivado de las columnas usadas por
-- src/infrastructure/mysql/fiscal_source_mysql_repository.py
-- y del dump original (fiscals.sql), que ya no se versiona por contener PII.

CREATE TABLE IF NOT EXISTS `user` (
  `id`                VARCHAR(36)  NOT NULL,
  `email`             VARCHAR(255) NULL,
  `groupId`           VARCHAR(36)  NULL,
  `name`              VARCHAR(255) NOT NULL,
  `password`          VARCHAR(255) NULL,
  `personId`          INT          NULL,
  `resetToken`        VARCHAR(255) NULL,
  `resetTokenExpires` DATETIME     NULL,
  `role`              VARCHAR(32)  NOT NULL DEFAULT 'FISCAL',
  `status`            TINYINT      NOT NULL DEFAULT 1,
  `supervisor_id`     VARCHAR(36)  NULL,
  `lastLoginAt`       DATETIME     NULL,
  `updated_at`        DATETIME     NULL,
  PRIMARY KEY (`id`),
  KEY `idx_user_role_status` (`role`, `status`),
  KEY `idx_user_personId` (`personId`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
