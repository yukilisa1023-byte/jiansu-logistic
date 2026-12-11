# 报价表读取 SOP（2026-12-10）

报价库是发货计划预览/比价/时效的源头。**源表更新后必须重导，否则页面渠道会缺或只剩一家。**

## 源文件位置

```
D:\物流报价表\欧洲\11月11号报价\
  输出\新增报价经济性\
    德国物流渠道产品经济性排名-*.xlsx   ← 主入口，全货代
    法国物流渠道产品经济性排名-*.xlsx
    英国物流渠道产品经济性排名-*.xlsx
    西班牙物流渠道产品经济性排名-*.xlsx
  *号源表\                              ← 货代原始报价（新货代/新渠道时核对）
    开源通达.xlsx / 第一卡航.xlsx / 嘀嗒嘀 BS+ZS / 六陆 / 智谷 / 欧克 / …
```

页面只做德/法/英/西/意；意大利没有独立排名表，渠道来自产品排名行里的其他表。

## 更新后操作

1. 一条命令检测+重导（2026-12-11 新增，推荐）：

```bash
# 默认 dry-run：按 sha256 对比库，只报告哪些国家变了
uv run python manage.py quotes_sync
# 目录默认读 .env QUOTE_RANKING_DIR；也可 --dir 传
uv run python manage.py quotes_sync --dir "D:\物流报价表\…\新增报价经济性"

# 真正重导（同 ref 整体替换旧行）
uv run python manage.py quotes_sync --apply
```

2. 手工重导也一样（同 ref 会整体替换旧行）：

```bash
uv run python manage.py quotes_import \
  --file "…\德国物流渠道产品经济性排名-20261113.xlsx" \
  --file "…\法国物流渠道产品经济性排名-20261113.xlsx" \
  --file "…\英国物流渠道产品经济性排名-20261113.xlsx" \
  --file "…\西班牙物流渠道产品经济性排名-20261113.xlsx"
```

3. 页面提醒：报价导入 / 经济性对比 / 时效对比 / 发货计划预览顶部会自动出现「排名表已更新但未重导」黄条（读 `.env QUOTE_RANKING_DIR`，sha256 比对）。见到就 `quotes_sync --apply`。

4. 输出里必须看两项：
   - `跳过=N`：非 0 会打印「跳过样例」；确认是无价格的占位行（如宁致卡车专线仓库递延），不是解析漏列。
   - `解析行 < 源行`：检查是否表头/渠道列缺失。
5. 验证渠道数（页面行数 = 报价库去重渠道数；`quotes_sync` 每次结束会自动打印）：

```python
from jiansu_logistics.quotes.analysis import tier_rows
from jiansu_logistics.quotes.models import Quote
for c in ("DE","FR","GB","ES","IT"):
    rows = tier_rows(c, None)
    n = len(rows)
    distinct = Quote.objects.filter(country=c).values(
        "carrier_id","channel","channel_original","mode").distinct().count()
    selfn = sum(1 for r in rows if r["tax"] == "自税/递延")
    print(c, n, distinct, "自税", selfn)
```

2026-12-10 基准（重导四国后）：

| 国家 | 渠道行 | 自税/递延 |
|---|---|---|
| DE | 374 | 155 |
| FR | 184 | 91 |
| GB | 153 | 93 |
| ES | 148 | 68 |
| IT | 87 | 41 |

> IT 无独立排名表（渠道来自其他产品排名行），2026-12-11 起 `quotes_sync` 不核对 IT，只跑 DE/FR/GB/ES；之后启用再纳入。
>
> 2026-12-10 发现：法国排名表 12-02 更新后库未重导，欧克国际「欧洲FBA空运递延 8-12天」整条缺失；重导后补回。**同类问题：排名表更新必须重导。**

## 税制识别规则（`quotes.analysis.quote_tax`）

1. 渠道名 + 原渠道名 + 原始行整行 JSON（表头/备注/服务名）一起识别
2. 否定词（不包税/不含税/非包税）→ 自税/递延；含自税/递延/PVA/VAT → 自税/递延；含包税 → 包税
3. 全行都没有线索 → 兜底自税/递延（业务口径：一般比包税便宜）
4. 自税/递延里没有时效的行保留，页面标「未知时效」，不按最晚天数删

## 其他注意

- 英美跨境空派 VIP 表里「欧洲空派递延」法国有价，但 C2/C4 标注**暂停**，不导入/不可用。
- 新启天/胜云/乐天/鸿泰辉 法国空运源表只有包税；自税/递延来自开源通达/宁致/欧克。
- 五国之外不导入（EUROPE_CODES 白名单，非欧忽略）。
- 重导只替换该文件来源的行；其他货代/源表不受影响。
- 2026-12-11 修复第一卡航新版 xlsx：数据行纯数字价格(13/12.4)曾被 `parse_weight_header` 当单值表头，整表解析 0 行；`_weights` 现在只认带 KG/公斤/内/+/≥ 的单元格。同批新增「英美跨境」走通用块解析。两条已补导入库。
