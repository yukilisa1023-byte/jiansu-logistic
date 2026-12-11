"""扫描排名表目录,内容有变化的国家自动重导(默认 dry-run)。

排名表更新后必须重导,否则页面渠道会缺(2026-12-10 法国漏导事故)。
本命令按文件 sha256 判断变化,只重导变了的国家;导完打印渠道数核对。

用法:
  uv run python manage.py quotes_sync --dir "D:\\物流报价表\\欧洲\\11月11号报价\\输出\\新增报价经济性"
  uv run python manage.py quotes_sync --dir ... --apply
"""
import hashlib
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from ...analysis import tier_rows
from ...freshness import RANKING_COUNTRIES, ranking_files
from ...importers import import_workbook
from ...models import Quote, QuoteSource

BASELINE = {"DE": 374, "FR": 184, "GB": 153, "ES": 148, "IT": 87}


class Command(BaseCommand):
    help = "扫描排名表目录,按 sha256 检测变化并重导(dry-run 默认,加 --apply 写入)"

    def add_arguments(self, parser):
        parser.add_argument("--dir", default=os.environ.get("QUOTE_RANKING_DIR", ""),
                            help="排名表目录(默认读 .env QUOTE_RANKING_DIR)")
        parser.add_argument("--apply", action="store_true", help="真正重导;默认只报告")

    def handle(self, *args, **opts):
        root = Path(opts["dir"] or "")
        if not opts["dir"] or not root.is_dir():
            raise CommandError(
                "缺排名表目录:--dir 传路径,或在 .env 配 QUOTE_RANKING_DIR")

        latest = ranking_files(root)
        if not latest:
            raise CommandError(f"目录里没找到德/法/英/西排名表: {root}")

        changed, failures = 0, []
        for code, path in sorted(latest.items()):
            try:
                sha = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as e:         # 文件被占用/共享断开,别抛裸 traceback
                failures.append(f"{code} {path.name}: 文件读不了({e})")
                self.stderr.write(self.style.ERROR(f"{code} {path.name}: 文件读不了({e})"))
                continue
            src = QuoteSource.objects.filter(ref=str(path.resolve())).first()
            if src and src.sha256 == sha:
                self.stdout.write(f"{code} {path.name}: 未变化")
                continue
            changed += 1
            state = "新文件" if not src else "内容变化"
            if not opts["apply"]:
                self.stdout.write(f"{code} {path.name}: {state}(待重导)")
                continue
            try:
                rep = import_workbook(path)
            except Exception as e:       # 单个国家失败不影响其余国家
                failures.append(f"{code} {path.name}: {e}")
                self.stderr.write(self.style.ERROR(f"{code} {path.name}: 重导失败 {e}"))
                continue
            self.stdout.write(
                f"{code} {path.name}: {state} -> 解析={rep['parser']} "
                f"渠道={rep['channels']} Quote行={rep['written']} "
                f"源行={rep['rows']} 跳过={rep['skipped']} "
                f"非欧忽略={rep.get('non_europe', 0)}")
            for sample in rep.get("skip_samples") or []:
                self.stdout.write(f"  跳过样例: {sample}")

        if changed and not opts["apply"]:
            self.stdout.write(self.style.WARNING(
                f"{changed} 个国家排名表有变化;加 --apply 重导。"))

        for c in (*RANKING_COUNTRIES, "IT"):
            rows = tier_rows(c, None)
            distinct = Quote.objects.filter(country=c).values(
                "carrier_id", "channel", "channel_original", "mode").distinct().count()
            selfn = sum(1 for r in rows if r["tax"] == "自税/递延")
            base = BASELINE.get(c)
            note = f" (2026-12-10 基准 {base})" if base else ""
            if c == "IT":
                note += " [IT 无独立排名表,仅核对]"
            self.stdout.write(f"{c}: {len(rows)} 行 / {distinct} 渠道, 自税 {selfn}{note}")

        if failures:
            raise CommandError(
                f"{len(failures)} 个国家没处理成功:\n" + "\n".join(failures))
