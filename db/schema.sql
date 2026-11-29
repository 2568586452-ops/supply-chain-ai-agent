CREATE DATABASE IF NOT EXISTS inventory_agent
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE inventory_agent;
 
CREATE TABLE strategy_version (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch_id      VARCHAR(40)  NOT NULL,
  sku_id        VARCHAR(40)  NOT NULL,
  version_no    INT          NOT NULL,
  trigger_reason VARCHAR(200),
  old_ss        DECIMAL(18,4),
  new_ss        DECIMAL(18,4),
  old_rop       DECIMAL(18,4),
  new_rop       DECIMAL(18,4),
  cost_delta    DECIMAL(18,4),
  sim_pass      TINYINT(1)   DEFAULT 0,
  created_at    DATETIME     DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_batch_sku_ver (batch_id, sku_id, version_no),
  KEY idx_sku_time (sku_id, created_at)
) ENGINE=InnoDB;
 
CREATE TABLE sku_metric_snapshot (
  id         BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch_id   VARCHAR(40) NOT NULL,
  sku_id     VARCHAR(40) NOT NULL,
  sku_class  VARCHAR(4),              -- 第七步大屏热力图需要 ABC 分类着色
  cv         DECIMAL(10,4),
  stockout_rate DECIMAL(10,4),
  turnover_days DECIMAL(10,2),
  slow_moving_ratio DECIMAL(10,4),
  drift_flag TINYINT(1) DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_batch (batch_id)
) ENGINE=InnoDB;

-- 漂移监测基线（drift_monitor 的「当前生效策略基线」持久化位置）
CREATE TABLE sku_baseline (
  sku_id     VARCHAR(40) PRIMARY KEY,
  sku_class  VARCHAR(4),
  base_mean  DECIMAL(18,4),
  base_std   DECIMAL(18,4),
  lt_mean    DECIMAL(10,4),
  lt_std     DECIMAL(10,4),
  review_cycle INT DEFAULT 7,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB;
 
CREATE TABLE manual_constraint (
  id         BIGINT AUTO_INCREMENT PRIMARY KEY,
  sku_id     VARCHAR(40) NOT NULL,
  lock_type  VARCHAR(30) NOT NULL,   -- lock / unlock / override_param / open_capacity
  param_key  VARCHAR(40),
  param_value DECIMAL(18,4),
  expire_at  DATETIME NULL,
  status     VARCHAR(12) DEFAULT 'active',  -- active / expired / unlocked（到期自动失效靠它去重提醒）
  version    INT DEFAULT 1,          -- 乐观锁：更新带 WHERE version=?（卡点 S7-02）
  operator   VARCHAR(60),
  reason     VARCHAR(200),           -- open_capacity 必须记录原因与责任人
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_sku (sku_id),
  KEY idx_status (status)
) ENGINE=InnoDB;
 
CREATE TABLE operation_log (
  id         BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch_id   VARCHAR(40),
  agent      VARCHAR(40),
  action     VARCHAR(80),
  before_val TEXT,
  after_val  TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;