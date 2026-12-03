# 领星全流程表（2026-12-02 版）

目标：⓪物流预览 → 建计划（线外）→ ①建STA → ②装箱 → ③分仓 → ④FBA箱唛+货代发票 → 人工核对 → ⑦货代下单 → ⑦.5 真实查单确认(fw_query) → ⑧货唛+FBA发阿姨 → 次日 ⑤追踪回填 → ⑨发货单 → 采购配货（外部）→ ⑩发货。
人工只碰 ②装箱、③分仓 两页 + ⑦下单前核对；其余命令自动，缺货/品名不符/多SKU一律停机报人。

| # | 步骤 | 命令 | 人/AI | 输入 | 写入/输出 | 现有护栏 | 可优化点 |
|---|---|---|---|---|---|---|---|
| ⓪ | 物流预览 | `logistics_preview`(交互式,方式/税制下拉) | 人工填参 | 国家/目标仓库(多选)/重量/时效要求/品类/税制 | 渠道建议(运费/时效/信用) | 欧洲白名单；时效未知不计入 ≤N 天 | 可接计划行自动带出重量/品类；结果留存历史 |
| 0 | 主数据同步 | `sync_master` / `sync_shipments` | 自动 | 领星接口 | 渠道/产品/库存/计划/发货单入本地 | upsert 幂等；发货单只清终态 7 天前；`pipeline_anomalies --stale-days` 查同步超 24h | 可加每日定时 |
| 1 | 建 STA | `plan_batches` → `pipeline_run --confirm RP…` / `sta_create` | 自动 | 计划明细 | 领星 STA；inboundPlanId 回写本地 | 单批次；混国家警告；部分行已有 STA 拒绝 | ⚠ 崩溃窗口：建单成功但回写前进程死 → 重跑会建第二个 STA（建议建单前写 pending 标记/重跑前必查 find_task） |
| 2 | 装箱 | `packing_show/save` 或页面 | 人工 | 箱规格/箱内SKU | 领星装箱 + 本地归档 data/packing | 总量==计划量；多 STA 拒绝；计划外 SKU 拒绝 | 页面操作不归档时状态偏早；可拉接口校验替代本地归档 |
| 3 | 分仓 | `placement_show/generate/confirm/rebuild` | 人工点确认 | 已装箱 STA | 领星分仓方案 ACCEPTED；本地写确认标记 | 确认报错回查 ACCEPTED；分到的仓≠目标仓→`placement_decide` 二选一(1刷仓/2接受当前)；刷仓作废→重建→搬箱→重分仓 | 网页端确认不写本地标记（状态可能偏早）；transport 串行慢 |
| 3.5 | 配送预约 | `delivery_show/commit` | 人工 | ACCEPTED 方案 | 领星送达档位 + SPD | 服务端重建档位，过期选择拒绝 | `transport_list` 每货件 ~14s 串行，可并发 |
| 4 | 箱唛 | `labels_fetch` / `pipeline_labels` | 自动 | FBA 货件 | PDF → data/labels | SHIPPED 后 code1000 只能页面导出 | 箱唛可提前到分仓确认成功即拉，缩窄断点窗口 |
| 4.5 | 货代表单 | `form_build`（forwarders）；新货代先 `template_scan` → **人工核对 layout JSON**（sheet/detail_start/head/cols/template）→ `form_build --layout-file` | 自动 | 箱 + 报关行 + 地址 | 单票导入单 xlsx | 缺报关行停；自税递延必须 VAT/EORI；地址库编码口径告警；layout 未核对不当作可信模板 | 重分仓后发货单 provider 为空 → 报「未知货代」；建议分仓确认时把货代落到本地计划 |
| 7 | 货代下单 | `fw_import` | 人工核对后确认 | 表单 + FBA | 货代平台运单 | 先查重（fail-closed）；确认闸=FBA；上传异常提示「状态未知先 fw_query」 | 新承运商（联航/拓进等）未在站点映射；可动态映射 |
| 7.5 | 真实查单确认 | `fw_query --site X --fba FBA…`（`pipeline_labels` 也会按 FBA 回查） | 人工/自动 | 平台运单 | 运单号 + 逐箱码 | **查不到 = 可能没下成功，停**；`pipeline_labels` 查不到只告警不阻断 | 建议 pipeline_labels 前置硬闸；当前下单结果以平台运单为准 |
| 5 | 追踪回填 | `pipeline_track` / `track_upload` | 自动 | 货代运单逐箱码 | 领星 updateShipmentTrack | 无码只报不写；LTL 走主运单 | 开放接口读不回，人工页面核；无法自动验证 |
| 9 | 发货单 | `sp_prepare → sp_precheck → sp_create`（pipeline_sp） | 自动（confirm=FBA） | ACCEPTED + STA + FBA + 店铺 | 领星发货单 | 缺货停机；confirm 集合全等；超时 sp_find 复查防重复建单 | 采购 lockStock 状态轮询可自动化提醒 |
| 10 | 发货 | `pipeline_send` / `sp_send` | 自动（confirm=全部单号） | 发货单 | 领星 sendGoods 扣库存 | 只发 status=0；多单必须全列 | 已修复；可加发货后回读校验（接口限制） |
| 10.5 | 费用预估 | `estimate_fees` | 自动 | 实时箱重 + 渠道分档价 | 领星预估栏 | 只写预估栏；欧克底重12/英10 | 其他家底重规则待货代确认；可配置化 |
| — | 阶段总览 | `pipeline_status` / `pipeline_run` | 自动 | 本地数据 | 阶段 + 下一步 | 多 FBA 取最落后 | status 仍本地判定，建议加 `--online` 校准模式 |

## 已修复（2026-12 审计批次）
- 确认闸集合全等（多单/多 FBA 必须全列）；sp_send 补 status=0 守卫
- 只读角色写接口 403；prune 只清终态
- status 多 FBA 聚合 + 「待分仓确认」档；空包装组不当已装箱
- STA 回查按 sid/最新非 VOIDED；sp_create 超时 sp_find 复查防重复建
- 配送提交服务端重建档位；pipeline_labels 多 FBA 各自 sid

## 2026-12-03 修复
- 建 STA 崩溃窗口：建单前按 planName 回查复用；提交前落 `data/sta_pending/` 标记，回写本地后清；刷仓走 `adopt_existing=False` 不复用作废旧任务
- 分仓确认快照货代 → `ShipmentPlan.provider_name`；`plan_provider()` 不依赖 FBA，重分仓后表单/货唛不再「未知货代」
- `pipeline_status --online`：STA 详情/装箱/分仓以接口为准，本地兜底，失败在异常列标 `online:`
- `delivery_view` 货件并发查 transport_list（14s/货件 → 约 1 个货件耗时）
- 货代站点映射：显式映射优先，站点名包含兜底；未接入货代报已接入清单

## 2026-12-03 第二批
- `plan_batches --plan`；`pipeline_anomalies --stale-days/--notify` 每日飞书日报（停滞 + 同步超期）
- 分仓确认成功立刻 best-effort 拉箱唛缓存
- `estimate_fees` 底重按货代/国家配置（`MIN_BOX_DEFAULT` + `ESTIMATE_MIN_BOX_JSON` 覆盖）

## 建议优化（按优先级）
暂无高优先项；网页端渠道确认按钮、箱唛缓存复用可在需要时再加。