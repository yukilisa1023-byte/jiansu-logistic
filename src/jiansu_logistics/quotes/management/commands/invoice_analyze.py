import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from jiansu_logistics.quotes.invoice_analysis import analyze_file, review_token

REVIEWS = Path(settings.BASE_DIR) / "data" / "invoice_reviews.json"


class Command(BaseCommand):
    help = "分析物流发票; 下单发票无合计行,人工核对后 --confirm <token> 锁定"

    def add_arguments(self, parser):
        parser.add_argument("--file", action="append", required=True, help="xlsx/xls,可重复")
        parser.add_argument("--provider", default="", help="货代名(启用专用解析器)")
        parser.add_argument("--confirm", default="", help="人工核对后原样输 token,逗号分隔可多张")
        parser.add_argument("--json", dest="json_out", action="store_true", help="输出 JSON")
        parser.add_argument("--out", default="", help="结果写文件")

    def _load_reviews(self) -> dict:
        if not REVIEWS.exists():
            return {}
        try:
            return json.loads(REVIEWS.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def _save_reviews(self, data: dict) -> None:
        REVIEWS.parent.mkdir(parents=True, exist_ok=True)
        REVIEWS.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")

    def handle(self, *args, file: list[str], provider: str, confirm: str,
               json_out: bool, out: str, **opts):
        reports, errors = [], []
        for f in file:
            try:
                rep = analyze_file(Path(f), provider)
            except Exception as e:  # 坏文件/格式错不中断整批,逐文件汇总
                errors.append(f"{f}: {e}")
                continue
            rep["token"] = review_token(Path(f), rep)
            reports.append(rep)
        if errors:
            for e in errors:
                self.stdout.write(self.style.ERROR(f"!! {e}"))

        reviews = self._load_reviews()
        wanted = {c.strip() for c in confirm.replace("，", ",").split(",") if c.strip()}
        if wanted:
            unknown = wanted - {r["token"] for r in reports}
            if unknown:
                raise CommandError(f"--confirm token 不匹配: {sorted(unknown)}")
            for r in reports:
                if r["token"] in wanted:
                    reviews[str(Path(r["file"]).resolve())] = {
                        "token": r["token"], "totals": r["totals"],
                        "verified_at": timezone.now().isoformat(timespec="seconds"),
                    }
            self._save_reviews(reviews)

        if json_out or out:
            payload = json.dumps(reports + ([{"errors": errors}] if errors else []),
                                 ensure_ascii=False, indent=2)
            if out:
                Path(out).write_text(payload, encoding="utf-8")
                self.stdout.write(self.style.SUCCESS(f"结果已写 {out}"))
            else:
                self.stdout.write(payload)
            if errors:
                raise CommandError(f"{len(errors)} 个文件解析失败(见载荷 errors)")
            return

        for rep in reports:
            meta = rep.get("meta") or {}
            key = str(Path(rep["file"]).resolve())
            verified = (reviews.get(key) or {}).get("token") == rep["token"]
            self.stdout.write(self.style.SUCCESS(f"\n{rep['file']}"))
            self.stdout.write(
                f"  表={rep['sheet']} 表头行={rep['header_row']} "
                f"渠道={meta.get('channel') or '-'} 订单={meta.get('order') or '-'} "
                f"箱数={rep.get('boxes') or '-'} 明细={len(rep['lines'])} 行")
            for cur, total in rep["totals"].items():
                self.stdout.write(f"  申报/费用合计: {total} {cur}")
            for w in rep.get("warnings") or []:
                self.stdout.write(self.style.WARNING(f"  !! {w}"))
            for desc, total in list(rep["by_description"].items())[:15]:
                self.stdout.write(f"    {desc}: {total}")
            if verified:
                self.stdout.write(self.style.SUCCESS(f"  人工核对: 已确认 token={rep['token']}"))
            else:
                self.stdout.write(self.style.WARNING(
                    f"  人工核对: 待确认 —— 核完加 --confirm {rep['token']}"))
        if errors:
            raise CommandError(f"{len(errors)} 个文件解析失败(见上)")
