# 见素物流板块

物流全流程 + 物流商报价分析系统,团队工具(≥20 人)。

## 技术栈

- Django 6 + Python 3.13 + uv(包名 `jiansu_logistics`;apps:`lingxing` 领星对接、`forwarders` 货代平台、`products` 商品库/报关、`quotes` 报价、`carriers` 物流商、`audit` 操作审计)
- 库:SQLite 单文件(`data/db.sqlite3`,WAL + busy_timeout),与应用同机部署;20 人经 Web 访问,不直接碰库文件。扛不住再 `.env` 填 `DATABASE_URL` 切 PostgreSQL,ORM 同一套
- 报价管理用 Django admin 后台(登录/权限/审计全部自带),复杂页面再做独立前端

## 系统框架

分层架构图(交互 HTML,可缩放/搜索/分视图):`docs/architecture.html`(源 JSON `docs/architecture.json`)。

- 外部:AstrBot 微信 bot(报价)、运营/采购(网页)、飞书打包群(箱唛/货唛 PDF)、领星开放接口、货代平台 ×6
- 本机:Web 控制台 `:8010` → Django 业务层(lingxing/forwarders/products/quotes) → SQLite + `data/` 文件产物
- 领星接口走云服务器 IP 白名单,本机需 `ssh -D 1080` 隧道;货代平台用 Playwright 会话

## 规划模块

- **领星对接** ✅ STA/货件/库存/装货计划全链路(建 STA→装箱→分仓→追踪→发货单→发货;开放接口仅云服务器 IP 白名单,本机走 `ssh -D 1080` SOCKS 代理)
- **微信对接** ✅ 企业 bot 收报价(`/quotes/bot/` webhook,复用 AstrBot 链路)
- **物流商报价** ✅ bot/Excel 入库(QuoteSource/Quote)→ 比价页;四国时效/经济对比表由外部脚本生成(meayll-kol/tools,源表→审计→四国工作簿)。**排名表更新后必须重导四国**,步骤/验证基准见 `docs/quote-import-sop.md`
- **Excel 读取** ✅ openpyxl 原始读取,原始整行进 `raw_json`;报价表逐行解析(品名/HS/单价/箱号/申报数量)
- **商品库/报关行** ✅ 507 产品 + 辅料 994 + 报关行 113 行;FBA 票按「箱号+申报数量→装箱 SKU」逐行匹配,品名冲突以文件为准、人工认款
- **货代平台** ✅ 运达通/欧克/百易/第一卡航/开源通达 5 家:登录、下单、货唛、查询、取消;追踪码回填领星(智谷为另一套系统,未接入)
- **亚马逊对接** — 预留

## 领星同步

开放接口只认云服务器 IP 白名单,本机必须先开 SOCKS 隧道:

```bash
ssh -i ~/.ssh/<你的密钥> -o ServerAliveInterval=30 -N -D 127.0.0.1:1080 <用户>@<云服务器IP>
# ServerAliveInterval 别省:服务器会掐长连接,不配几分钟断
```

另开窗口:

```bash
HTTPS_PROXY=socks5h://127.0.0.1:1080 HTTP_PROXY=socks5h://127.0.0.1:1080 \
NO_PROXY=127.0.0.1,localhost uv run python manage.py sync_shipments
```

全量分页 upsert 发货单到 `Shipment` 表(已实测 1494 单,二跑 0 新增 = 幂等)。

主数据同步(实测 382 渠道 / 507 产品 / 918 库存行 / 128 发货计划):

```bash
uv run python manage.py sync_master                 # 全部: sellers,channels,products,inventory,plans
uv run python manage.py sync_master --only sellers,channels,plans
```

**领星 API 自检页**:登录后开 `http://127.0.0.1:8010/lingxing/`,点「跑接口自检」逐项打真实接口
(token / 发货计划 / 渠道 / 产品 / 库存),显示当前出口 IP。runserver 也要挂代理:

```bash
HTTPS_PROXY=socks5h://127.0.0.1:1080 HTTP_PROXY=socks5h://127.0.0.1:1080 \
NO_PROXY=127.0.0.1,localhost uv run python manage.py runserver 8010
```

保留策略:发货单是领星派生的**工作缓存**,同步后自动删 7 天前的(`--prune-days 7`,删了 VACUUM 回收)。领星是源数据,删了重拉即可。**例外:报价是本项目唯一副本(bot/Excel 来,领星没有),不做时间清理;备份 = 复制 `data/db.sqlite3` 文件。**

## 目标管线(用户 2026-11-30 定)

⓪物流预览(选国家/目标仓/时效) → 领星建计划(线外,发货渠道以计划为准) → ①建STA 自动 → ②装箱 人工 → ③分仓确认 人工
→ ④FBA箱唛 + 货代发票 自动 → 人工核对(invoice_verify) → ⑦货代下单 人工看货单/发票一眼
→ ⑦.5 真实查单确认(fw_query,平台查得到运单才算下单成功) → ⑧货唛+FBA 发阿姨(飞书打包群)
→ 次日 ⑤追踪回填 自动 → ⑨发货单生成 自动 → 采购配货(外部) → ⑩发货 自动

人工只碰 装箱、分仓 两页 + 货代下单前的货单/发票确认。分配库存(lockStock)归采购管理,不在本工具。

### 命令串联

```bash
uv run python manage.py pipeline_run --plan RP…                 # 自动到下一个闸口
uv run python manage.py pipeline_run --plan RP… --confirm RP…   # 无 STA 时建 STA
uv run python manage.py pipeline_run --plan RP… --overwrite --warehouse CDG7-60300   # 内置货代表单要地址库编码
uv run python manage.py pipeline_labels --plan RP…              # 下单后从货代平台下货唛
```

`pipeline_labels` 按计划里的 FBA 查货代运单，下载系统标签到 `data/fw_labels/<货代>/<计划>/`;会话失效先 `fw_login --site <货代>`。

多票加速(2026-12-07):`pipeline_run` 各票发票生成、`pipeline_labels` 各票查单下载、`pipeline_track` 各票追踪查询都并发跑(输出仍按 FBA 顺序);每票内部有写接口或确认闸的步骤未并发。实测(经服务器 SOCKS 隧道):发货单详情 1.05s、`plan_context` 1.2s;`pipeline_status --online` 10 计划串行 23.0s → 并发 17.5s,余下时间是客户端 0.6s/次限流间隔。

建 STA 防重复(2026-12-03):提交前按 planName **完全相等**+sid 回查领星:唯一有效任务才复用,多个候选拒绝;提交前落 `data/sta_pending/` 标记,进程在回写 inboundPlanId 前死掉时重跑会被拦下,确认领星没建出来后删标记再重试。成功回写本地后标记自动清。

发飞书给打包：

```bash
uv run python manage.py feishu_chats                    # 拿群 chat_id
uv run python manage.py feishu_send_labels --plan RP…  # 发群
uv run python manage.py feishu_send_labels --plan RP… --to aunt@company.com --to-type email
```

单聊不需要加好友:填对方 open_id/user_id/email,机器人直接发 1:1;外部租户用户可能发不了,发群最稳。

飞书自建应用需开机器人、权限 `im:message` / `im:resource` / `im:chat:readonly`，拉进打包群，`.env` 填 `FEISHU_APP_ID/SECRET/CHAT_ID`。

发送去重:按「接收目标 + 内容 sha256」记台账 `data/feishu_sent/<批次>.json`;中途失败重跑只补失败/新增文件,已发过的 PDF 和文本不重复刷屏(文件内容变了会当新文件再发)。

⚠️ 打包群只发两类 PDF:**FBA 箱唛**(`…BoxLabels.pdf`)+ **货代系统货唛**(`<运单号>.pdf`)。物流发票、货代下单表单是给平台的,别发群。

状态推进:
- 无 STA → 建 STA(只支持单批次,必须 `--confirm 计划号`)→ 停在人工装箱
- 有 STA 无箱 → 停在人工装箱
- 有箱未确认分仓 → 停在人工分仓
- 分仓已确认 → 自动下载箱唛 + 按货代出各家发票/货单 → 停在人工核对后 `fw_import`

⚠️ 自动出票有两个已知断点:
1. **箱唛**:货件一旦 `SHIPPED`,开放接口 `printFbaLabels` 一律回 code 1000(设计如此),只能去领星 STA 页「单个导出」——箱唛必须在发货前拉。
2. **货代解析**:provider 来自领星发货单的物流商字段;FBA 重分仓后本地发货单不含该 FBA 时解析为空 → 报「未知货代」。此时用 `form_build --provider <货代>` 手动指定,以实际下单的货代为谁就指定谁。

下单后追踪回填:

```bash
uv run python manage.py pipeline_track --plan RP…                 # dry-run:只查货代逐箱码
uv run python manage.py pipeline_track --plan RP… --write --confirm RP…
```

会话失效直接 `fw_login --site <货代>` 无头重登;货代还没出逐箱码时只报不写。

追踪回填后生成发货单:

```bash
uv run python manage.py pipeline_sp --plan RP…                 # dry-run:生成 spec + 库存预检
uv run python manage.py pipeline_sp --plan RP… --write --confirm <FBA号>
```

库存不足直接停机报人(`sp_precheck`),不绕道;创建成功后再由采购 `lockStock`。

确认闸统一口径:`--confirm` 必须把待操作单号**全部**原样列出(逗号分隔),集合不全等即拒绝;`sp_send` 与 `pipeline_send` 一样只发 `status=0`;只读角色(viewer)调写接口一律 403。最后:

```bash
uv run python manage.py pipeline_send --sn SP…                 # dry-run:核对实时状态
uv run python manage.py pipeline_send --sn SP… --write --confirm SP…
```

只发 `status=0`(待发货);已发货/待配货跳过,不混发。

异常巡检:`pipeline_anomalies [--limit 30] [--plan RP…] [--online] [--stale-days N] [--notify]`
- 本地:混国家/多 STA/缺 FNSKU/缺 SKU 映射
- `--online`(需 SOCKS 隧道):已确认分仓货件明细 vs 计划行 MSKU 对账;「货件有、计划缺」标异常(换物流商/待重建),「计划有、未进货件」提示
- `--stale-days N`:计划创建超 N 天还停在未发货阶段 → 停滞告警;同时检查最近同步是否超 24h
- `--notify`:清单推飞书群(`--chat` 或 `FEISHU_CHAT_ID`)。每日定时建议:

```bash
0 9 * * * cd /opt/jiansu && uv run python manage.py sync_master && \
  uv run python manage.py pipeline_anomalies --stale-days 3 --notify >> logs/watch.log 2>&1
```

`plan_batches --plan RP…` 只对单个批次出分批提案/混国家提示。

阶段总览(`pipeline_status`)带「异常」列:混国家、多 STA、缺 FNSKU、缺 SKU 映射会直接标出;货件装箱明细 MSKU 不在计划行(常见于换物流商/待重建的计划)在生成发货单时报「异常」并停止,这类计划等重建即可,不必手工补。

阶段总览:

```bash
uv run python manage.py pipeline_status --limit 30
```

页面 `http://127.0.0.1:8010/lingxing/pipeline/` 用本地数据判定计划处在哪一档、下一步命令;装箱/分仓若在领星网页操作、本地未归档,可能显示偏早一档 —— 命令加 `--online` 逐计划查 STA 详情/装箱/分仓校正(需 SOCKS 隧道;跨计划并发查,请求发起间隔仍由客户端锁定串行):

```bash
uv run python manage.py pipeline_status --limit 30 --online
```

## 计划规则(用户 2026-11-30 定,已告知运营)

**一个 R 计划 = 一个国家 + 一个目标仓**。RP 是批次，可以包含多个国家/多个 R 计划；别把 RP 当计划硬拒。
工具护栏:`plan_batches` 发现混国家计划警告;`packing_*` 发现计划挂多个 STA 直接拒绝并列出批次,要求拆批次。**不做工具内拆批(用户 2026-12-07 定):混国家/多 STA 计划一律拒绝,运营在领星线外拆成单国家计划再用工具;`data_audit` 每日列出待拆计划(未处理行),拆完自动消失。**
`sta_create` 成功后把返回的 inboundPlanId 回写到本地计划行(不再靠 planName 猜)。

## 第②步 装箱

页面 `http://127.0.0.1:8010/lingxing/packing/?plan=RP…`:选计划 → 看包装组计划量 → 编辑箱子(尺寸/重量/箱内 SKU 数量)→ 总量校验 → 输入计划号确认 → 写入领星。
(本项目固定跑 **8010**;8000 被同机 kolhub 项目占用,别抢)

```bash
uv run python manage.py packing_show --plan RP261130001                 # 只读:计划量+当前箱
uv run python manage.py packing_save --plan RP261130001 --file boxes.json --confirm RP261130001
```

boxes JSON: `[{items:[{msku,quantity}], dimensions:{length,width,height}(cm), weight:{value}(kg)}]`。
校验:总量必须==计划量、拒计划外 SKU、尺寸重量必须正数;写入走 `setLocalPackingInformation`,归档 `data/packing/<批次号>.json`。

## 第③步 分仓 + 配送预约

页面:`/lingxing/placement/?plan=RP…`(生成/重新生成方案、核对目标仓、确认)、`/lingxing/delivery/?plan=RP…`(渠道有时效档案才自动选送达档;运输方式/档位推不出时页面强制人工选,不再默认陆运/30天;承运=其他承运人+SPD,逐货件提交)。

```bash
uv run python manage.py placement_show --plan RP…        # 只读
uv run python manage.py placement_generate --plan RP…    # 异步生成
uv run python manage.py placement_confirm --plan RP… --option <id> --ships sh1,sh2 --confirm RP…
uv run python manage.py placement_rebuild --plan RP… --target-wh BER8 --confirm RP…   # 刷仓库:作废STA→重建→装箱照搬→重分仓→核对目标仓
uv run python manage.py placement_decide --plan RP… --target-wh BER8   # 分到的仓≠目标仓:1刷仓/2接受当前(只读,加 --write --confirm 执行)
uv run python manage.py delivery_show --plan RP…         # 只读(transport_list 每货件 ~14s)
uv run python manage.py delivery_commit --plan RP… --confirm RP…   # 自动选档+首个SPD+推断方式

配送提交服务端重建档位:页面传的 window/时间不再直接采用,服务端按当前 ACCEPTED 方案重取有效档位,过期/伪造选择会被拒。
```

确认分仓报错会回查真实状态:已 ACCEPTED 即视为成功,只捎带原因。确认成功立刻 best-effort 拉 FBA 箱唛缓存到 `data/labels/`,失败只提示不撤销确认(`SHIPPED` 后接口就锁了,越早拉越稳)。确认时把货代按渠道快照到 `ShipmentPlan.provider_name`;重分仓后领星发货单还没跟上新 FBA,表单/货唛仍能解析出货代(不再报「未知货代」)。
**刷仓库**(换目标仓):作废当前 STA → 按计划重建(沿用旧发货地址)→ 装箱自动照搬(轮询新包装组最多 55s)→ 自动重新分仓 → 按输入的目标仓代码核对新方案,没分到就报实际仓库。亚马逊目的仓由平台分,接口不能直接指定,刷仓库=重建后再看分到哪。页面:目标仓输入框 + 双确认;已 VOIDED 容错跳过。

## 第④步 箱唛 / 第⑤步 追踪

```bash
uv run python manage.py labels_fetch --plan RP… [--ships id1,id2]   # 热敏100×100 → data/labels/
uv run python manage.py track_boxes --plan RP… --ship sh…           # 列箱子拿 boxId
uv run python manage.py track_upload --plan RP… --ship sh… --fba FBA… --pairs pairs.json --confirm RP…
# LTL 用 --freight-bill 主运单号;pairs JSON=[{box_id,tracking_id}]
```

箱唛有硬截止:货件 `SHIPPED` 后 `printFbaLabels` 回 code 1000,只能让操作者在领星 STA 页手动「单个导出」存 PDF。

开放接口读不回追踪码,回填后人工去页面核。

## 第⑨步 发货单(自动生成 spec)

```bash
uv run python manage.py sp_prepare --plan RP…   # 用已确认分仓+STA详情+FBA号+buyer店铺主数据生成 spec(先 sync_master --only sellers)
uv run python manage.py sp_precheck --spec data/sp_specs/RP….json
uv run python manage.py sp_create --spec data/sp_specs/RP….json --confirm <FBA号>
uv run python manage.py sp_send --sn SP… --confirm SP…           # 采购配货完成后
```

spec JSON 形状(由 `sp_prepare` 自动生成):

```json
{"wid": 9120, "logistics_channel_id": 10011639, "expected_arrival_date": "2026-12-15",
 "list": [{"seller_id": "A2XXXX", "marketplace_id": "ATVPDKIKX0DER",
           "shipment_id": "FBA15...", "fulfillment_network_sku": "X00...",
           "sku": "AIO-BRE-03CL1P", "num": 100}]}
```

app 发货单写权限已用不存在单号探针验证(code 1000 业务失败 = 有权限)。
分配库存(lockStock)不归本工具 —— 采购管理负责;工具等 status -1→0 后继续发货。

## 费用预估

```bash
# 默认 dry-run,只算不写
uv run python manage.py estimate_fees --sn SP… --sn SP…

# 单价与货代报价表不一致时手动覆盖(元/kg)
uv run python manage.py estimate_fees --sn SP… --rate SP…=21

# 写入预估栏(不发货);--confirm 必须原样列全目标单号
uv run python manage.py estimate_fees --sn SP… --write --confirm SP…
```

国家只认本地 Seller 档案(country 字段),查不到就报错,不再从店铺名后缀猜。计费重 = 逐箱 max(毛重, 长宽高/6000);底重按货代/国家配置(`estimate_fees.MIN_BOX_DEFAULT`,欧克欧洲 12kg/英国 10kg)。其他家待货代确认;临时改口径用 `ESTIMATE_MIN_BOX_JSON='{"百易":{"*":5},"欧克":{"GB":9}}'` 覆盖。
单价取领星渠道自带分档价(`Channel.raw_json.freight`),不是货代报价表;报价表更低/更高时用 `--rate` 覆盖。
只处理 `status=0` 待发货;已发货/已配货跳过。实际费用栏原值回传保留。

## 笔记同步（Trilium）

- 流程表 + 流程图同步脚本：`python tools/trilium_sync.py --diagram docs/lingxing-flow.svg`
- 子笔记：流程表(HTML 表)；原笔记「领星端」后：流程图(当前 SVG 矢量,PNG 可换)
- 配置在 `.env`(不入库)：`TRILIUM_BASE/TRILIUM_TOKEN/TRILIUM_PARENT_ID/TRILIUM_JOURNAL_ID`
- 幂等:表格按标题复用子笔记;流程图按 sha256 跳过未变化;ETAPI 上传附件接口此版本不可用,图片走 data URI(Trilium 自动转附件/直接渲染)

**交互版 HTML(手动一次)**:Trilium 编辑器里把 `docs/lingxing-flow.html` 拖进笔记 → 运行 `python tools/trilium_attach_link.py` 自动补「打开交互流程图」链接(ETAPI 附件上传接口这版不可用,只能网页端手动拖)。

## 物流商信用（事故档案）

全流程图：`docs/carriers-flow.html`（源 JSON 同名，交互可缩放）。

丢货/破损/延误/理赔记录在 `carriers.CarrierIncident`。

- 录入：`carrier_incident_add --carrier 运达通 --kind lost --ref FBA… --sku … --qty 2 --desc …`（后端入口,填运单/FBA 自动关联发货单);批量维护走 `/admin/carriers/carrierincident/`

```bash
uv run python manage.py carrier_trust            # 汇总:发货票数/丢货/破损/延误/丢货率/理赔合计
uv run python manage.py carrier_score --carrier 运达通 --score 70 --note "私下知道丢过件"  # 人工评分
uv run python manage.py carrier_score --carrier 运达通 --clear                              # 清除人工分
uv run python manage.py carrier_trust --demo     # 无数据时插 DEMO 样例
uv run python manage.py carrier_trust --demo-clear  # 删除 DEMO 样例
```

丢货率 = 丢货事故数 ÷ 领星发货票数（按物流商名匹配，匹配不上只报事故数）。理赔状态:未报/已报/已赔/拒赔。

**人工评分**:`Carrier.manual_score`(0-100)+说明,补录系统不知道的丢件/服务问题;**最终分=min(自动分,人工分)**,人工分不能抬高自动分;Django admin 或 `carrier_score` 维护。

信用分(运营参考,权重在 `carriers/services.py` 顶部):100 起扣——丢货率每 1% 扣 10(上限 40)、延误率每 1% 扣 5(上限 20)、每条拒赔扣 8、每条丢货未报扣 5;A≥90 / B≥75 / C≥60 / D。

事故填了运单/FBA/计划号后，后台保存时自动关联领星发货单；存量批量回填 `carrier_incident_link`（dry-run → `--write --confirm <条数>`），物流商与发货单不一致会报警。

**物流商骨架（2026-12 审计修复）**：
- `Carrier.aliases` 别名：报价表/领星叫法不同（欧克 vs 欧克国际、运达通 vs 运达通卡航、百易 vs 百易卡航、智谷 vs 智谷供应链），事故录入/关联/信用分分母均按别名匹配
- `carrier_sync`：规范名+别名、合并重复物流商（报价/事故转过去再删）、按领星发货单补齐缺失物流商骨架；只做欧洲，日本/美国/自提/海外仓不建；dry-run → `--write --confirm <条数>`
- 事故保存时快照 `shipment_sn`（发货单 7 天缓存清掉后仍可追溯）

## 物流预览（第⓪步，先于建计划）

运营先填：要发什么（品类/重量）、要走什么方式、时效要求多少天、税制偏好；工具从**欧洲报价库**挑最合适渠道回报。

```bash
uv run python manage.py logistics_preview          # 交互式:按提示逐项填(推荐运营用)
uv run python manage.py logistics_preview --country DE --weight 50 --days 30 --warehouse DTM2,BER8   # 参数式(仓库可多选)
uv run python manage.py logistics_preview --country GB --weight 20 --days 15 --mode air --product 耳塞 --tax 包税
```

交互式输入流程:国家 → **目标仓库(按国家联动,多选:空格勾选/a全选/回车确认;空=不限)** → 货物/品类(可空) → 总重 kg → **运输方式(↑/↓ 下拉选择,方向键+回车;数字直选也可)** → 时效要求天数(可空) → **税制(↑/↓ 下拉:不限/包税/自税递延)**;出建议后问「再查一票?」。仓库给了会优先按报价行 destination 过滤(报价表无分仓明细时用通用价并提示)。非交互环境(管道/脚本)自动退化为数字/逗号序号输入,缺参会直接报错。

- 渠道按「该重量预估运费」低到高；同渠道多产品行自动去重取最低价
- `--days` 给了就**只算时效已知且 ≤N 天**的渠道（时效未标注的不算满足，会提示条数）
- 输出含：物流商 / 渠道 / 方式 / 税制 / 时效 / 元每KG / 预估运费 / **物流商信用等级**
- 只读；价格不含偏远/超材积/单票最低计费，实际以下单当日报价为准
- 欧洲白名单：非欧国家直接拒绝

## 报价（2026-12 解析重做：按货代分家）

全流程图：`docs/quotes-flow.html`（源 JSON 同名，交互可缩放）。

- **只做欧洲**：DE/FR/GB/ES/IT/PL/NL/BE/AT/DK/SE/FI/IE/PT/GR/HU/RO/BG/SK/SI/LT/EE/LV/LU/HR/CZ/CH/NO/MT/CY 白名单；美/加/日/澳/墨等在入库与比价/时效分析时一律剔除（导入统计显示「非欧忽略」）；`quotes_prune_non_europe` 可清历史非欧行

- **排名表导入**（`quotes_import`）：章节标题/承运商残缺行不再清空表头（原实现会把后续渠道整段丢掉）；跳过行计数输出 `解析= 渠道= Quote行= 源行= 跳过=`，源行>解析行必须核查
- **货代源表解析器分家**：
  - 嘀嗒嘀 BS/ZS → `raw_nextsls.parse_didadi`（收货地/目的区域/仓库编码块，≥21KG+/100KG内/≥800KG 档，国家+仓库维度去重）
  - 六陆-AAF → `raw_nextsls.parse_liulu`（国家/邮编/渠道代码/时效 表头）
  - 智谷/第一卡航/开源通达 → 原专用解析器升级：重量表头全家族（`21KG-100KG`/`≥21KG+`/`10KG+`/`100KG内`/CBM）、国家识别加城市/分区（温哥华/美西/洛杉矶）、合并单元格填充、子块渠道名更新、`seen` 键含仓库
  - 第一卡航新版 xlsx（2026-12-11）：`_weights` 只认带 KG/公斤/内/+/≥ 的单元格，价格数字不再被误判成重量表头
  - 英美跨境（2026-12-11）→ 通用块解析
  - 其他已知货代文件名 → 通用块解析兜底；认不出仍存档不猜
- **保留策略修正**：同物流商+渠道去重键加入**国家**（泛欧同名渠道在德/法/英/西各留各的，不再互相删）；网页上传 ref 改 `upload:<sha256>`，同内容重传整体替换
- **分析口径**：
  - 原始货代表（无产品维度）按「通用渠道」进时效页（product 空即通用；下拉可选）
  - 重量按区间映射：21-50→20KG、51-100→50KG、101+→100KG（不再只认 weight_min 恰等 20/50/100）
  - 无时效渠道保留在「未知时效」组，不再丢行
  - 比价按渠道去重取最低价（top 语义=渠道数），同一渠道不再被多产品行占满名额
- 存档（上传/bot 失败）写 sha256 + 文件副本说明，可事后补解析


导入「物流渠道产品经济性排名」工作簿(每产品一个 sheet,每重量档一条 Quote):

```bash
uv run python manage.py quotes_sync                             # 按 sha256 检测四国排名表变化(默认 dry-run)
uv run python manage.py quotes_sync --apply                     # 只重导变了的国家
uv run python manage.py quotes_import --file "…德国物流渠道产品经济性排名-20261113.xlsx"
uv run python manage.py quotes_compare --country DE --weight 50 --mode air --product 耳塞
uv run python manage.py quotes_import_tiers --dir "D:\物流报价表\欧洲	月11号报价\输出\新增报价时效分层" --provider 欧克国际 --replace-provider   # 时效分层表更新后刷新该货代报价库
uv run python manage.py quotes_channel_match                    # 报价渠道名 ↔ 领星渠道名对齐检查(只读)
```

**排名表变化提醒**:`.env` 配 `QUOTE_RANKING_DIR` 指向四国排名表目录后,报价导入/经济性对比/时效对比/发货计划预览页会自动检测文件 sha256,不一致时顶部显示「排名表已更新但未重导」。`quotes_sync` 结束时自动打印五国渠道行数对照 2026-12-10 基准。

- 页面 `http://127.0.0.1:8010/quotes/` 上传:同事转发货代文件后在这里上传;xlsx 经济性表自动解析,xls 先存档
- **上传/Bot 文件同步源表**:配置 `.env` 的 `QUOTE_SOURCE_DIR`(当前指向货代源表目录),网页/Bot 收到的 Excel 会复制进去;同内容不重复写,同名不同内容加时间戳不覆盖历史;同步失败只告警,不影响入库。路径记在 `QuoteSource.synced_path`
- 页面 `http://127.0.0.1:8010/quotes/compare/` 按国家+计费重+方式+产品关键词比价,从低到高
- `quotes_import` 同路径重导会整体替换该文件旧行;原始整行进 `Quote.raw_json`
- `Quote.channel` = 领星命名,`Quote.channel_original` = 货代原渠道名;两个都保留,原表有啥存啥,不改写
- 原表同时有多个「原渠道」列会直接报错,不猜哪列
- `Quote.product` = sheet 名(如 `01犀牛角硅胶耳塞`),比价时可按产品过滤
- 重量档 20/50/100KG 各一条,区间用下一档 -0.01 作上限

### AstrBot 收报价 webhook

服务器上的 AstrBot 插件把私聊收到的报价文本/xlsx 转发到 `http://127.0.0.1:18010/quotes/bot/`。18010 由本机反向 SSH 隧道映射到本地 8010(`tools/serve_local.ps1` 随服务启动,`ssh -R 127.0.0.1:18010:127.0.0.1:8010`);隧道断了 bot 上传会失败,重启本地服务即可恢复。发 xlsx 不用带关键词;文本消息需含「报价/价格/渠道/承运/截单」。2026-12-11 起上传成功/失败都会微信回执(失败带原因,如「没解析到欧洲报价行」),插件已开 `reply_ack`。

```http
POST /quotes/bot/
X-Bot-Token: <WECHAT_BOT_TOKEN>
Content-Type: application/json

{"sender":"货代A","message_id":"m123","text":"德国卡航 21kg+ 19.5",
 "file_name":"德国报价.xlsx","file_b64":"...","country":"DE"}
```

- token 不对 403;同 `message_id` 幂等,重复返回 `duplicate`
- 文本落 `QuoteSource(kind=bot)`;xlsx 自动解析入库;xls 先存档
- 文件上限 20MB;只收 xlsx/xls
- 同一物流商+渠道(优先货代原渠道名)只留**最新两版**导入报价,更老版本的 Quote 自动删(按来源采集时间)

## 物流发票分析

```bash
uv run python manage.py invoice_analyze --file "C:\Users\admin\Desktop\货件信息\物流下单发票-滑雪镜.xlsx"
uv run python manage.py invoice_analyze --file 账单.xlsx --json --out result.json
```

- 自动认两种表头(2026-12 加固:空行不再截断明细;数量列优先级 申报数量>数量>单箱数量;合计行币种缺失回退明细币种对账;多币种按 (币种,费用项) 分组不相加;公式无缓存/金额缺失显式告警;欧式小数 1.234,56 正确解析)
  - 物流下单发票(中文):`中文品名 + 申报单价 + 数量`,金额=单价×数量,读服务/订单号/币种
  - 货代账单(英文/中文):`Description + Line Total/金额`
- 输出:订单、渠道、箱数、明细行数、各币种合计、按费用项汇总
- 新货代版式:在 `quotes/invoice_analysis.py` 的 `PROVIDER_PARSERS` 注册 `provider -> 解析函数`,命令加 `--provider`
- 原始报价表目前只有智谷 `.xls/xlsx` 自动解析;其他货代版式未核对,先存档不猜

## 商品库

产品本体复用 `lingxing.Product`(采购价 + 净重/毛重/箱规/描述,batchGetProductInfo 补);映射/报关/辅料/待认领/判定在 `products` app。全流程图:`docs/products-flow.html`(源 JSON 同名,交互可缩放)。

```bash
uv run python manage.py sync_master --only products   # 产品基础列表
uv run python manage.py products_detail --all         # 领星详情:净重/箱规/描述/辅料
uv run python manage.py products_link                 # 计划明细 → MSKU 映射
uv run python manage.py customs_scan                  # 扫 Desktop\货件信息\<货代>\*.xls 首行 → 报关行
uv run python manage.py customs_backfill_family       # 同系列继承品名/HS/申报价/材质等(默认 dry-run,--apply 写入,checked=suspect)
uv run python manage.py customs_harvest_invoices --dir "C:\Users\admin\Desktop\货件信息"   # 从历史发票回收(只认带 SKU 列的行;--apply 写入)
uv run python manage.py customs_harvest_forwarders [--site 欧克] [--limit 40] [--apply]  # 从货代平台运单发票回收(FBA 关联 SKU,会话过期先 fw_login)
uv run python manage.py products_show --sku X         # 单 SKU 全貌
uv run python manage.py products_gaps                 # 缺口
uv run python manage.py products_verdict --file <文件> --sku X --verdict accept|reject   # 单行文件
uv run python manage.py products_verdict --file <文件> --sku X --verdict accept --line L001  # 多产品文件按行
uv run python manage.py shop_tax --sid 7 --country FR --vat FR… --eori FR…   # 店铺税号档案
uv run python manage.py shop_tax --list                # 列出全部店铺税号
uv run python manage.py customs_attach                # 未挂 SKU 的报关行补挂(dry-run)
uv run python manage.py customs_attach --online       # 读原始报关表逐行 + 领星箱子数量匹配
uv run python manage.py customs_attach --online --write --confirm <条数>
uv run python manage.py customs_relabel --online    # 必需:按箱号+装箱数量逐行重对齐品名/HS/单价(不按品名猜)
```

报关国家/货代优先从发货计划取:FBA → 计划行国家,渠道 → 渠道货代名;文件名/文件夹名只做兜底,**凡是用了兜底推断的行标 `checked=suspect`**,`products_gaps` 统计、`products_show` 显示「待核查」,人工 `products_verdict` 后才转 accepted/rejected。计划纠正后重扫会清掉旧国家/旧货代同源行,不产生重复。
- `--online`:报关表逐行解析(品名/HS/单价 + 行内箱号 + 申报数量)→ 领星 `listShipmentBoxes` 箱内 SKU/数量。单 SKU 行按「箱号→申报数量→品名」定;整箱合计/剩余合计行(申报数量 == 箱内全部/未认领数量之和)按整箱申报套到该箱所有 SKU。混款票、多 FBA 混单票都走这条。
- 无 `--online`:FBA → 计划明细反查,唯一命中才挂;同父体兄弟款(同款多色/码)整票展开每款一条。
- 只有「箱号+申报数量」唯一命中装箱 SKU 才挂;多 SKU 只认产品库**精确同名**;匹配不到留人工。文件名带 `VN` = Vine 先行测试货件,输出打标。
- **无 FBA 的多产品报关表按行拆**:每行一条 Customs(`line_key=L001…`)+ 一条待认领;判定按行 `--line L001`(或 `--name/--hs` 选行),不会整文件一刀切。有 FBA 的文件仍按货件挂 SKU。
- 表里没有 FBA 的多为**海外仓单**(货件不走亚马逊 FBA),这批单独处理,暂不纳入补挂。

规则:报关行键 = (SKU × 货代 × 国家);`sku` 空串 = 未挂(不猜,进待认领);判定镜像 `data/customs_verdicts.json`。

店铺税号:表 `ShopTax`(店铺 sid/店铺名 × 国家 → VAT/EORI/注册公司/地址/店铺链接),后台 `/admin/products/shoptax/` 或 `shop_tax` 命令维护。自税递延出表单/发票时按发货店铺×国家自动取,取不到才报错;**优先级:命令行 `--vat/--eori` > 店铺税号档案 > 同 FBA 真发票默认值**。

VAT/EORI 缺失会记入待认领(`vat:<店铺>:<国家>`),提示「VAT信息暂时缺失待补充(找运营要)」;`products_gaps` 可看数量。`shop_tax` 补齐 VAT+EORI 后自动清提醒。
实测 2026-12-02:产品 507(净重/箱规全覆盖)、辅料 994、映射 216、报关行 113 行(未挂 8 条全为海外仓单,留专项;FBA 票全部挂上)。

## 物流发票(2026-12 收紧,生成 ≠ 可下单)

```bash
uv run python manage.py invoice_build --fba FBA… --plan RP… --tax 自税递延 --vat FR… --eori FR… --warehouse CDG7-60300
uv run python manage.py invoice_verify --file "data/forms/…xlsx" --by 张三
```

- **缺任何必填字段 → 整单失败不落盘**:报关行精确优先 (SKU×规范货代×国家);没有精确行时沿用**同 SKU 同国家**其他货代的备案(品名/HS/申报价按 SKU 固定,2026-12-11 定),同国多份互相矛盾则不猜、报错;仍不跨国家串用。混装箱/空箱/缺图片/币种不符全部报错列出
- 收件人地址按 FBA 从已确认分仓方案精确取,取不到失败,绝不落模板样例地址
- 申报币种按国家映射(欧 EUR、GB GBP、CH CHF、NO NOK、DK DKK、SE SEK、PL PLN、CZ CZK、HU HUF、RO RON、BG BGN);没映射直接报错,不默认 EUR
- 头部报关方式/交税方式必须明确;自税递延必须 `--vat/--eori`;模板样例(包税/12000rmb 保险/样例地址)一律清空覆盖
- 开源通达模板坐标修正:申报币种 F9、VAT F10、EORI F11、注册公司 F12、注册地址 F13、保险金额 F14、店铺链接 F16
- 模板放 `data/templates/`(桌面旧路径兜底)
- **生成后写 `.UNVERIFIED` 标记;必须人工核对品名/HS/单价/税号/地址/金额,跑 `invoice_verify --file … --by 核对人`(记 sha256)后才能 `fw_import`**,pipeline_run 在未核验前只给 invoice_verify 提示,不给下单命令


```bash
uv run python manage.py invoice_build --fba FBA… --plan RP…                  # 通用模板
uv run python manage.py invoice_build --fba FBA… --plan RP… --layout 开源通达
uv run python manage.py invoice_build --fba FBA… --plan RP… --no-images      # 调试用,不嵌图
```

- 一箱一行;混装箱(一箱多 SKU)**不自动拆**,列出来人工处理;混装箱走 `form_build`(它一箱多行展开),`invoice_build` 只适合单 SKU 箱。
- `invoice_build --layout auto` 依赖 provider 解析(见上文断点②),解析不到就显式给 `--provider`。
- 箱/箱内 SKU/图片取 `listShipmentBoxes`;报关字段取 `Customs(SKU×货代×国家)`,英文名从报关源表 `raw_json` 的「英文品名」列取;采购价/净重/描述取 `Product`。
- 缺报关行/图片不静默:逐箱报 `缺 cn/en/hs/price` 或 `图片没拿到`;图片按 SKU 去重后并发下载(最多 6 张),整单缺一张仍失败。
- 模板:`Desktop\货件信息\物流下单发票-资料填写 - 海外仓.xlsx`(通用)、`开源通达\开源通达滑雪镜德国.xlsx`;产物 `data/forms/<布局>发票_<FBA>.xlsx`,图片缓存 `data/img_cache/`。

## 货代平台

```bash
uv run python manage.py form_build --plan RP… --fba FBA… --warehouse CDG7-60300 [--provider 欧克]   # 货代按计划解析;--warehouse 必填
uv run python manage.py fw_login --site 欧克        # Playwright 无头自动登(其余家失败转可见窗口)
uv run python manage.py fw_query --site 欧克 --fba FBA…   # 运单 + 逐箱追踪码
uv run python manage.py fw_import --site 欧克 --file 表单.xlsx --confirm <文件里抓到的FBA号>  # 下单(先查重)
uv run python manage.py fw_query --site 欧克 --fba FBA…   # ⑦.5 真实查单确认:查不到=可能没下成功,停
uv run python manage.py fw_label --site 欧克 --sn <运单号>
uv run python manage.py fw_cancel --site 欧克 --sn <运单号> --confirm <运单号>
```

会话/账密沿用 `D:\Claude\meayll-kol`(`YDT_HOME` 可改);登录用装了 playwright 的全局 Python。`fw_login` 把站点 URL 一并传给登录子进程(`--site X --url …`),新增 nextsls 货代只改本项目 `sites.py`,不用同步改 meayll 的站点表。货代域名强制直连,不走 SOCKS。

货代名到平台站点:只认 `sites.py` 显式映射,不做名字包含猜测;未登记直接报「未接入」,先补映射。配送预览 `delivery_view` 改为货件并发查 transport_list(原 14s/货件串行)。

货代侧护栏:查单解析不出结构直接报错(查重 fail-closed);只读查询(运单列表/明细)网络抖动自动重试一次,取消/下单等有副作用的请求绝不自动重发;上传网络异常返回「状态未知,先 fw_query 核实」;取消先拦已收货/转运等不可撤状态,接口接受后回查「已取消」页签才算成功——有些平台不支持接口取消,会明确要求去网页/联系货代,不假装成功;运达通自税递延必须 `--channel`(不默认包税);不带 `--warehouse` 会用分仓仓码并打印告警(地址库要「仓码-邮编」)。飞书只发箱唛/货唛两类 PDF(命令内 allowlist)。

`fw_import` 表单口径:只收 .xls/.xlsx;客户单号扫全部 sheet 前 100 行×50 列,大小写归一;公式无缓存值时读公式串兜底;文件含多个 FBA 时 `--confirm` 必须逗号原样列全(查重也覆盖全部)。查重排除「已取消」运单——取消后可以重下同一 FBA,标签也不会拿旧取消单。

**表单生成**(`form_build`):已确认分仓地址 + 领星箱(`listShipmentBoxes`,必须传 `shipmentConfirmationId`;箱号 `FBA…U000001` 与模板同口径)+ `Customs` 报关行按 SKU 填充。缺任何 SKU 报关行直接停,不猜。模板坐标移植自 meayll-kol(`data/templates/` 四家底版);DISPIMG 嵌入图片清掉;不做 WPS 公式重算——运达通老模板若含 VLOOKUP 需人工 WPS 另存一次。

**图片**:模板有图列时,先按产品链接下载;链接没图/下载失败 → 按 `--pic-dir` 目录找同名(SKU 或 MSKU)图片,再不行弹本地文件选择框逐张选;都拿不到就整单失败(不静默漏图),确实不贴图加 `--no-images`。

**新货代接入**:`template_scan --file 模板.xlsx` 生成 layout JSON 后,必须人工核对 `sheet / detail_start / head / cols / template` 五项(扫描只是结构猜测);核对通过再用 `form_build --layout-file 该.json --template 模板.xlsx`。未核对的 layout 不当可信模板。

**表单口径(2026-12-03 自检收紧)**:`form_build` 生成后同样写 `.UNVERIFIED`,必须 `invoice_verify --file … --by …` 才能 `fw_import`;税制按渠道名推导并清掉模板样例税制/备注;自税递延 VAT/EORI 按发货店铺×国家从 `ShopTax` 自动取,取不到才报错(`--vat/--eori` 可覆盖);币种按国家填——英国英镑、其余欧元(欧克/第一卡航用「英镑/欧元」,百易用 `GBP/EUR` 代码);清关方式跟税制——自税递延=一般贸易清关、包税=买单报关;报关行精确优先,缺精确行时沿用同 SKU 同国家其他货代备案(矛盾则报错,不跨国家);模板首行样例产品字段不再兜底,缺报关字段留空交给人工核验。
⚠️ `--warehouse`(地址库编码)当前默认用分仓目标仓码(如 BER8),老流程教训:最终收货仓以箱唛标签为准(BER8→POZ1 案例),换仓后人工核对。

**地址库编码**:必须与货代平台地址库一致。运达通格式 = 仓码-邮编(`CDG7-60300`),只给 `CDG7` 平台会报「找不到地址库」,`--warehouse` 传平台那串。

**税/服务口径(法国、英国)**:走**自税递延**(不包税 PVA),不是包税。VAT/EORI 必填且**跟店铺绑定**(同国家不同店铺号不同),用 `--vat/--eori` 传:
- 法国:`FR90910819259` / `FRCN910819259`
- 英国自税递延:`GB468647929` / `GB468647929000`(包税是另一套 `GB487395334` / `GB487395334000`)
运达通服务名实测:`欧盟卡航-包税`、`英国卡航-自税递延`、`英国卡航-包税`。
税号/电话/链接价不再继承模板样例值(旧票 GB 号、12345678 都不会再落表),没有就留空。

**上传协议(2026-12 起)**:`excel_new_import_save` 从 multipart 改成 JSON `{name, file: "data:<mime>;base64,…"}`;旧 multipart 会被 nginx 403。`portal.upload_form` 已切换,`tests.py::UploadFormTest` 锁协议。

## 数据审计 / 操作审计

```bash
uv run python manage.py data_audit                 # 孤儿/缺口/待处理清单(只读)
uv run python manage.py data_audit --notify        # 清单推飞书
```

检查:产品缺净重、MSKU 未映射、报关行 SKU 不在产品库、未挂/兜底可疑、货代未建档案、非欧报价、导入失败来源、VAT/EORI 缺失(两项都齐才算有)、事故未关联、STA 中断标记、超 7 天未核验表单。

> MSKU 唯一键是 `(msku, sid)`,同 MSKU 不同店铺各挂各的 SKU 属正常,不再报「一码多 SKU」。

每天跑一次(飞书清单):
```bash
0 9 * * * cd /opt/jiansu && uv run python manage.py data_audit --notify >> logs/audit.log 2>&1
```

操作审计:`AuditLog`(`/admin/audit/auditlog/`)记录 `carrier_score`、`shop_tax`、`products_verdict` 等人工写操作(前后值、操作人);Django admin 自带改动另有 LogEntry。

代码审计 agent:`.claude/agents/backend-auditor.md`(只读,查猜测逻辑/fail-closed/确认闸/数据一致性;模型 `deepseek-v4-pro`,前后端完成、测试阶段再启用)。

## 2026-12-03 后端自检修复

- 领星:渠道时效未知不再默认 30 天/陆运,运输方式与送达档位必须人工选;`delivery_commit` 强校验。
- STA:建单前回查 planName 完全相等 + sid;接口失败或同名任务不唯一返回 `TASK_UNCERTAIN`,停止建单而不是当「不存在」;提交前落 `data/sta_pending/` 防崩溃重复建。
- 发票:自动调 `form_build` 时透传渠道,确保税制/清关/VAT 闸按计划渠道判定;缺图在非交互环境不再弹窗卡住。
- 商品库:无 FBA 报关表同产品多箱只留一条;重扫按「品名+HS+单价」认回已挂产品,不覆盖人工结论;accept 会撤掉旧 reject;SKU 解析成功后清旧未认领。
- 报价上传:网页/Bot 文件名消毒、网页补扩展名/20MB 校验;`.xls` 存档后重复 message_id 幂等。
- 飞书发标签:同内容文件一次运行内去重,避免重复刷屏。
- 审计:`data_audit` 修 None sid 排序;VAT/EORI 必须两项齐全才不报;`AuditLog` 覆盖人工写操作。
- 当前真实数据缺口:2 条滑雪镜报关行缺 SKU(证据不足,待人工)、12 组店铺×国家缺 VAT/EORI(待运营)。

## 2026-12-07 性能与稳定性优化

目标:压缩管线过程墙钟,不碰写接口和人工确认闸。提交 `f42659d` / `467269f` / `208829e` / `69cf201` / `18d04d4`。

**并发(只读步骤;有副作用/确认闸一律不并发)**
- `pipeline_run`:多票 FBA 的货代解析+发票生成并发,每票输出缓冲、按 FBA 顺序打印。**stdin 是交互终端时自动串行**(form_build 缺图会弹 Tk,不能进子线程)。
- `pipeline_labels`:各票 `find_by_fba → fetch_boxes → download_labels` 并发;manifest/打印回主线程。
- `pipeline_track`:各票货代查单+逐箱码并发;回填领星仍逐票串行。
- `pipeline_send`:多发货单状态核对并发;真正发货一次接口。
- `pipeline_status --online`:跨计划并发(4)+ 单计划内 STA 详情/装箱/分仓三路并发;请求发起间隔仍由客户端锁串行。
- `form_build`:箱/分仓方案/STA 详情三路并发;产品图按 SKU 预取。
- `invoice_build`/`invoice_ops.build`:箱明细与分仓地址并发;地址内部方案+详情并发;产品图按 SKU 并发下载。

**缓存**
- FBA→发货单索引(`invoice_ops._fba_index`):一次构建约 0.22s,之后约 5ms;按 `(行数, Max(synced_at))` 失效,同步落库自动重建。
- 发货单详情按 `shipment_sn` 缓存实时 FBA 集合:同单多 FBA 只打一次 `getInboundShipmentListMwsDetail`。**详情失败不缓存**,避免把发货单永久判成无此 FBA。
- `form_builder.invoice_defaults` 按 `(目录, 货代, FBA)` 缓存,一次管线不重复扫历史发票。
- `form_build` 渠道复用 `plan_context`,详情失败才退回本地发货单扫描。

**稳定性**
- 货代只读查询(运单列表/明细)网络抖动自动重试 1 次;取消、下单、上传等有副作用的请求**绝不自动重发**。
- 领星客户端限流计数加锁(限制的是请求发起间隔,不串行等待响应)。
- 图片/标签下载写临时文件再原子替换;Windows replace 冲突短暂重试;临时名带 pid+线程/纳秒,避免并发半包。
- `pipeline_send --sn` 空值不再 `ThreadPool(0)` 崩溃。
- 新建/重建 STA、装箱、分仓确认、发货、发票核验等原有闸门零改动。

**实测(经服务器 SOCKS 隧道,出口 120.24.36.83)**
- token 0.34s;发货单详情 1.05s;`plan_context` 1.2s。
- `pipeline_status --online` 10 计划:串行 23.0s → 并发 17.5s;余下受 0.6s/次请求发起间隔约束。
- 数据里多 FBA 计划目前全是混国家多 STA(需运营拆),拆干净后多票并发收益才会体现。

**规则确认(2026-12-07)**
- 混国家/多 STA 计划**不在工具内拆批**:一律拒绝,运营在领星线外拆成单国家计划;`data_audit` 每日列出待拆计划(未处理行),拆完自动消失。

**自检**:独立 reviewer 审了全部改动,修了交互弹窗进线程、图片/标签非原子写、空单号崩溃、详情失败缓存中毒、渠道兜底丢失;测试 220 通过。

## 外接端口 / 网络面(2026-12-07 审查)

**本机(开发机)**
- 监听:`8000` python(kolhub,`0.0.0.0`)、`7897` efanapp(仅 127.0.0.1)、`3389` RDP / `445` SMB / `5357` WSD。网络位置=公用,防火墙三档全开;入站放行里只有 5357,RDP/SMB 实测未放行。
- 本项目 `8010` 只在 `runserver` 时监听,默认 127.0.0.1。
- 领星 SOCKS 隧道 `1080` 只绑 127.0.0.1,用完即关。

**服务器 120.24.36.83**
- UFW 默认拒绝入站,放行 `22/80/443/6199`;6199 无监听(空规则)。**移除规则需手动**(2026-12-11 自动改防火墙被安全策略拦截):`ufw delete allow 6199/tcp`。
- 外网实测可达:`22` SSH、`80/443` nginx(`www.meayll.com`,80→443 跳转)。
- `18088` Trilium:2026-12-11 起宿主机只发布 `127.0.0.1:18088`(`/opt/trilium/run.sh` 的 `-p`),容器内仍 8080;备份 `run.sh.bak-20261211`。本机访问/同步走 SSH 本地转发:
  ```bash
  ssh -N -L 18088:127.0.0.1:18088 root@120.24.36.83
  ```
  `.env` 已改 `TRILIUM_BASE=http://127.0.0.1:18088`。
- `8000` SillyTavern:2026-12-11 改 `config.yaml` 的 `listenAddress.ipv4=127.0.0.1`/`ipv6=[::1]`,pm2 已重启。`6185` AstrBot:配置 profile 会覆盖 `cmd_config.json` 的 host,改用 pm2 环境变量 `DASHBOARD_HOST=127.0.0.1` 后 `pm2 save` 固化。两者外网实测均不可达。
- SSH **已加固**(2026-12-07):`PasswordAuthentication no`、`PermitRootLogin prohibit-password`、fail2ban 已装并启用 sshd jail;配置备份 `/root/sshd_config.bak-20261207`。当前仅密钥可登录。

**项目外接**
- 入站:开发 `8010`;上线需 gunicorn + nginx + TLS + 登录/角色(尚未部署)。
- 出站:领星 openapi(服务器 IP 白名单;本机经 1080 SOCKS)、货代 `*.nextsls.com`(强制直连)、飞书 `open.feishu.cn`、图片 CDN、IP 查询服务、Trilium、微信 bot URL。
- 凭据:`.env`、`data/`、SQLite、货代会话(`.ydt_state.*`)均在 `.gitignore`;货代会话文件在 `D:\Claude\meayll-kol`。
- 已加生产护栏(`DEBUG=0` 生效):必须显式 `DJANGO_SECRET_KEY`;`CSRF_TRUSTED_ORIGINS` 环境变量;Secure Cookie/HSTS/SSL 跳转(纯内网 HTTP 可 `DJANGO_SSL_REDIRECT=0` 关);反代必须传 `X-Forwarded-Proto`。

**风险清单**
1. ~~HIGH:Trilium 18088 公网 HTTP~~ — **已修**(绑 127.0.0.1 + SSH 转发;外网实测关闭)。
2. ~~HIGH:SSH 密码登录 + root 密码 + 无 fail2ban~~ — **已修**(仅密钥登录 + fail2ban;当前连接与密钥登录已验证正常)。
3. ~~MED:中继服务绑 0.0.0.0~~ — **2026-12-11 已修**:Trilium 18088 / SillyTavern 8000 / AstrBot 6185 全部只绑 127.0.0.1,外网实测不可达。**UFW 6199 空规则仍在**,删规则需人工执行(见上)。
4. LOW:本机 kolhub `8000` 仍绑 `0.0.0.0`;**Windows 防火墙有 2 条重复的 Python313 `python.exe` 入站放行(Public、任意端口)**,同进程开的 8000/8010 对局域网可达。改规则需要管理员,当前账号被锁(见 windows-admin-restricted);先在应用侧决定 8000 是否要保留局域网访问。
5. 云端安全组本机无法查看,来源 IP 白名单需在阿里云控制台配。

## 2026-12-09 追踪发货自动化与发货单实战

详见 [`docs/session-2026-12-09.md`](docs/session-2026-12-09.md)。

- 追踪回填/自动建单/自动发货接入页面与 autosync;`ship_auto` 只认货代实时逐箱码
- 计划体检加全阶段实时审计(`plan_audit.py`);建单前审计+库存+清单/STA 三重校验
- 发货单 payload 重建:`sys_wid` + `box_list` + `logistics_list_type=1` + 物流费用/分摊
- 支持亚马逊后台自建货件(无 STA);库存预检把锁定计入物理在库
- 当前半自动调校:后台自动写暂停,页面手动可用

## 常用命令

```bash
uv run python manage.py runserver        # 本地起服务
uv run python manage.py createsuperuser  # 建管理员,之后 /admin/ 登录
uv run python manage.py test jiansu_logistics
uv add <pkg>
```

## 密钥

复制 `.env.example` 为 `.env` 填值,不入库。
