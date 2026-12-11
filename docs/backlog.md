# 见素物流 · 待办与版本目标

更新于 2026-12-11。

## v1.1 目标（用户 2026-12-11 定）

1. ~~**bot 上传失败可见**~~ — **2026-12-11 已完成**：插件 `astrbot_plugin_quote_bridge` 改为成功/失败都回微信，失败带原因；`reply_ack=true`。改动前备份 `main.py.bak-20261211` / 配置 `.bak-20261211`。
2. **海外仓报关专项**：无 FBA 的报关文件（海外仓单）解析、挂 SKU、表单生成；当前暂缓，未挂行全为海外仓单。
   - 参考内存：报关行键 = (SKU × 货代 × 国家)；SKU 空串进待认领，人工 `products_verdict` 认款。

## 报关信息补录(2026-12-11)

自动补录已做:同系列继承、历史发票、货代平台运单发票(五家)。最近半年发货 86 个 SKU 中 79 个已有完整报关信息,全部 `checked=suspect` 待核。

**运营补 7 个**(多为新品,系统/货代/发票均无历史数据):

```
CP-WIN-SUP-6P、CP-WIN-SUP-BK16P、HUXIwin、MEA-SHG-03BKM、
TK-Black_L、TK-White_M、earpk2
```

入口:`/lingxing/customs-missing/?plan=RP…` 或商品库/后台;补完一次后同 SKU×国家 自动复用。
回填/回收命令:`customs_backfill_family`、`customs_harvest_invoices`、`customs_harvest_forwarders`。

## 嘀嗒嘀接入(未完成)

嘀嗒嘀是独立 SaaS(`https://vip.mydidadi.com`,API 前缀 `/tms-saas-oms/`),不是 nextsls 系。登录可通,但 order/list 直接调用返回「提交数据不合法,协议参数」,需要按它自己的请求协议做适配(登录态、订单查询、详情/发票、标签)。账号由用户提供(不入库)。

## 其他未决

- `/admin/` Django 后台是否统一「宣纸台账」皮肤：用户未答，不做。
- 缺货/辅料体检的跳转与运营指引：2026-12-10 用户要求再改，具体方案待给。
- 20 人部署形态：当前本机 waitress + 局域网 8010，未上云（服务器 2C/1.6G 不够）。
