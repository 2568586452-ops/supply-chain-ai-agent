---
name: inventory-simulation-skill
description: Run Monte-Carlo inventory simulation to evaluate service level, holding cost and stockout risk under a replenishment policy. Do not approximate results manually; invoke the simulation API.
---
# Inventory Simulation Skill
Call local FastAPI POST endpoint:
`http://127.0.0.1:8000/skill/inventory-simulation-skill`

Request body JSON schema:
{
  "sim_days": number,
  "initial_stock": number,
  "review_cycle": number,
  "order_up_to": number,
  "lt_mean": number,
  "lt_std": number,
  "demand_mean": number,
  "demand_std": number,
  "hold_cost": number,
  "stockout_cost": number
}

Returned fields: service_level, avg_inventory, total_hold_cost, total_stockout_cost, total_cost.
Use this skill to compare different replenishment strategies after baseline parameters are calculated.
