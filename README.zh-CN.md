# Supply-Chain AI Agent — 库存策略自迭代智能体

> 中文说明。英文主文档见 [README.md](README.md)（国际通用范式，内容以英文版为准）。

持续监测 SKU 绩效，在工厂硬约束下自动重算库存策略，仿真回测通过后才生效，
结果实时推送可视化大屏，并支持人工双向干预——所有变更落审计台账。

## 解决什么问题

- 上千 SKU 无法人工逐个调参，漂移事后才发现
- 缺货与呆滞反复发生
- 通用大模型能写公式，但算不准、守不住约束

## 架构（mermaid 图见英文版 README）

ERP/WMS 需求流 → 计算 Skill → DSH 六 Agent 编排（scheduler → drift_monitor →
optimizer → simulation → archive_push → manual_reflow）→ 蒙特卡洛仿真回测 →
MySQL 台账 → WebSocket 推大屏 → 人工约束回流下一轮。

## 快速开始

```bash
git clone https://github.com/2568586452-ops/supply-chain-ai-agent.git
cd supply-chain-ai-agent
cp skill-api/.env.example skill-api/.env    # 填 MySQL 连接信息
make install && make db-init && make api    # 依赖 → 建表 → 服务起在 8010
```

打开 <http://127.0.0.1:8010/dashboard/index.html>；内置需求模拟器默认每 10 秒
自动跑一轮（`.env` 中 `SIM_AUTO=0` 可关）。手动触发一轮：`make demo`。

## 关键设计

- **计算与决策分离**：所有数值来自注册 Skill，模型只做路由
- **约束优先级**：人工锁定 > 工厂硬约束 > 规则模板，监测层/寻优层双重校验
- **熔断**：仿真未通过的候选参数只留档、永不生效，转人工告警
- **人工回流**：锁定必填到期时间（到期自动失效）、乐观锁 409、operation_log 全程追溯
- **可复现**：新旧策略用同一条需求序列回测，随机种子固定

## 验收与测试

- 端到端验收：`skill-api/acceptance_test.py`（29 项，需 MySQL）
- 单元测试（CI，无需数据库）：`make test` —— 覆盖安全库存 z 值/√提前期换算、
  在途到货时点、约束裁剪可行性、意图路由边界

## 数据声明

`data/mock_sku_demand.csv` 为程序生成的合成数据，不代表任何真实企业。

## 许可证

[MIT](LICENSE)。
