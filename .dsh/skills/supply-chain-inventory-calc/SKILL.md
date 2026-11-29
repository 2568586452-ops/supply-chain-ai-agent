---
name: supply-chain-inventory-calc
description: When quantitative inventory calculation is needed, compute CV, EOQ, safety stock, ROP and stockout cost via local API. The model MUST NOT derive these formulas by itself; call the local API endpoint for numeric results.
---
# Supply Chain Inventory Calc
Call local FastAPI POST endpoint:
`http://127.0.0.1:8000/skill/supply_chain_inventory_calc`

Request body JSON schema:
{
  "action": string, // required. Enum: ["calc_cv", "calc_eoq", "calc_safety_stock", "calc_rop", "calc_stockout_cost"]
  "demand_list": number[], // optional, for calc_cv
  "annual_demand": number, // optional, for calc_eoq
  "order_cost": number, // optional, for calc_eoq
  "hold_cost_per_unit": number, // optional, for calc_eoq
  "lt": number, // optional, for calc_safety_stock / calc_rop
  "service_level": number, // optional, for calc_safety_stock / calc_rop
  "demand_std_daily": number, // optional, for calc_safety_stock / calc_rop; this is daily demand standard deviation
  "avg_demand_per_day": number, // optional, for calc_rop
  "stockout_qty": number, // optional, for calc_stockout_cost
  "unit_gross_margin": number, // optional, for calc_stockout_cost
  "extra_cost": number // optional, for calc_stockout_cost
}

Notes:
- calc_safety_stock / calc_rop use demand_std_daily (daily std), the system will automatically multiply by sqrt(lt) to get lead-time standard deviation
- calc_rop requires avg_demand_per_day, lt, service_level, demand_std_daily together
- calc_stockout_cost requires stockout_qty, unit_gross_margin, extra_cost

Use this skill after inventory-optimization decides which metrics need quantification.
Do NOT compute manually.
