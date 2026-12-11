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

## 嘀嗒嘀接入(2026-12-11 收工状态)

- 已完成:登录/查单/逐箱追踪/标签下载/取消/发票回收
- 下单:改用平台模板 **id 226「客户货物运输托运书」**(`startRow=2`;id 222 只是参考模板)。生成器 `didadi_order_build` 用 WPS COM 填值+浮动图片,上传带 `excelTemplateId=226`
- **卡点**:接口上传回 status 12,但平台订单列表/导入日志查不到订单;已生成 `data/forms/嘀嗒嘀_RP261211001.xlsx`,待人工在「专线单票导入」页上传验证
- FBA 箱唛已拉到 `data/labels/RP261211001/FBA15N2HZ7LG.pdf`;货唛等订单出现后下载;飞书因此未发
- 注意:别再自动重传下单,避免空批次/重复单

## 嘀嗒嘀接入(旧记录)

独立 SaaS(`https://vip.mydidadi.com`,API `/tms-saas-oms/`)。`forwarders/didadi.py` + `gateway.py`:
- 登录:全局 Python Playwright 取 token,状态 `.ydt_state.didadi.json`;`fw_login --site 嘀嗒嘀` 可重登
- 查单:`fw_query --site 嘀嗒嘀 --fba …`(订单 list 本地筛 FBA,详情取逐箱追踪码)
- 追踪:`pipeline_track` 已接(gateway 派发);标签:`fw_label`/`pipeline_labels` 已接(打印接口 type=LABEL&id=304 专线面单-有fba,可用 `.env DIDADI_LABEL_TPL` 换模板)
- 回收:`customs_harvest_didadi`
- 下单:官方「专线单票导入」模板已下载(`data/templates/嘀嗒嘀_专线单票导入模板.xlsx`);上传接口 `/dedicateline/order/upload/dedicatedInvocie` **上传即导入**,`get/invoice` 轮询 status 12=成功/11=逐行错误;`didadi_import --file --apply` 已实现。**自动生成模板还未做**:需要「指定路线」代码(模板示例 NTEST001;历史订单里字段叫 hubInCode,如 S-EU01S)与客户编码 SZADSM 的维护值,以及 FBA 仓库收件人/图片/链接必须与平台记录一致。
- 取消已接 `fw_cancel --site 嘀嗒嘀`;现有历史单 FBA 不在计划明细,旧单无法映射 SKU

## 其他未决

- `/admin/` Django 后台是否统一「宣纸台账」皮肤：用户未答，不做。
- 缺货/辅料体检的跳转与运营指引：2026-12-10 用户要求再改，具体方案待给。
- 20 人部署形态：当前本机 waitress + 局域网 8010，未上云（服务器 2C/1.6G 不够）。
