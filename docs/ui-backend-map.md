# 后端 → 前端 能力对照(逐条)

图例:✅ 页面已接 · 🆕 本次新建 · 🔧 CLI 保留(理由) · ⏳ 待接

## lingxing 领星

| 后端 | 前端入口 | 状态 |
|---|---|---|
| plan_batches | 统筹起始台「分批提案」预览 | ✅ |
| sta_create / pipeline_run(建STA) | 统筹起始台待建STA行「建 STA」按钮 | ✅ |
| pipeline_run(推进) | 统筹起始台 | ✅ |
| pipeline_status | 统筹起始台(plan_stages) | ✅ |
| pipeline_anomalies | /anomalies 页面 | ✅ |
| packing_show / packing_save | 装箱页 | ✅ |
| placement_show / generate / confirm / rebuild | 分仓页(+多轮/进度) | ✅ |
| placement_decide | 保留 CLI:交互式二选一(1刷仓/2接受),页面用 刷仓库+确认 等价覆盖 | 🔧 |
| delivery_show / commit | 头程物流配送设置页(含 generateTransportList) | ✅ |
| labels_fetch | 箱唛页(生成 FBA 箱唛/卡板标签) | ✅ |
| pipeline_labels | 箱唛页「从货代平台下货唛/系统标签」 | ✅ |
| track_boxes / track_upload | 追踪页(手工逐箱回填) | ✅ |
| pipeline_track(货代查码) | 追踪页「从货代平台带出追踪码」→ 核对后回填 | ✅ |
| sp_prepare / sp_precheck / sp_create / sp_send | 发货单页 | ✅ |
| sp_find | 发货单页「查创建结果」 | ✅ |
| sync_master / sync_shipments | 自检页同步按钮 | ✅ |
| estimate_fees | 装箱页内嵌运费预估(按当前箱规/渠道分档实时算,不写库) | ✅ |
| team_user | 保留 CLI:账号批量建,一次性 | 🔧 |

## forwarders 货代

| 后端 | 前端入口 | 状态 |
|---|---|---|
| form_build | 发票页(经 invoice_build 自动调用) | ✅ |
| fw_query / fw_label / fw_cancel / fw_import | 货代页(查询/标签/取消/上传导入) | ✅ |
| fw_login | 货代页「登录该货代」 | ✅ |
| feishu_send_labels | 箱唛页「发到飞书群」(含 dry-run) | ✅ |
| template_scan | 保留 CLI:新货代模板勘察,一次性 | 🔧 |

## products 商品/报关/发票

| 后端 | 前端入口 | 状态 |
|---|---|---|
| invoice_build | 发票页 | ✅ |
| invoice_verify | 发票页「核验」按钮(人工闸) | ✅ |
| products_show / products_gaps / products_detail / products_link | 商品库页(搜索/缺口/补字段/详情) | ✅ |
| customs_scan / customs_attach / customs_relabel | 商品库·报关行页(扫描/补挂/改名,dry-run 优先) | ✅ |
| products_verdict | 商品库·MSKU 映射页「认领判定」 | ✅ |
| shop_tax | 保留 admin:/admin/products/shoptax/ | 🔧(Django admin 已覆盖) |

## carriers 物流商

| 后端 | 前端入口 | 状态 |
|---|---|---|
| carrier_trust | /carriers/ 信用总表(发货票/丢货率/拒赔/信用分/等级/理赔) | ✅ |
| carrier_incident_add | /carriers/ 录入事故(运单/FBA 自动关联发货单) | ✅ |
| carrier_score | /carriers/ 人工评分(只压低,含清除) | ✅ |
| carrier_sync | /carriers/ 骨架同步(dry-run + 条数确认) | ✅ |
| carrier_incident_link | /carriers/ 事故关联回填(dry-run + 条数确认) | ✅ |

## quotes 报价

| 后端 | 前端入口 | 状态 |
|---|---|---|
| quotes_import 等 | 报价页(上传) | ✅ |
| quotes_compare | /quotes/compare/ 经济性排名(国家+产品,按运输方式分组,20/50/100KG 价+排名) | ✅ |
| tiers | /quotes/tiers/ 时效分层(国家+产品,同速簇+跨路径近时效) | ✅ |
| logistics_preview | /quotes/preview/ 第⓪步「发货计划建立预览」(国家+总重+仓/方式/时效/税制 → 候选渠道) | ✅ |
| invoice_analyze / channel_match / prune | 保留 CLI:分析/清洗工具 | 🔧 |

## audit

| 后端 | 前端入口 | 状态 |
|---|---|---|
| data_audit | /anomalies 页「跑数据审计」 | ✅ |
| AuditLog 表 | 审计页列表 | ✅ |
