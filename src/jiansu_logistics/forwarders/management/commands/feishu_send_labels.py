import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import feishu


class Command(BaseCommand):
    help = "把 FBA 号 + 下载好的货唛 PDF 发到飞书群(阿姨打包贴标)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--chat-id", default="", help="飞书群 chat_id,默认 FEISHU_CHAT_ID")
        parser.add_argument("--to", default="", help="单聊接收人 open_id/user_id/email")
        parser.add_argument("--to-type", default="open_id",
                            choices=["open_id", "user_id", "email", "chat_id"])
        parser.add_argument("--dry-run", action="store_true", help="只打印,不发")

    def handle(self, *args, plan: str, chat_id: str, to: str, to_type: str,
               dry_run: bool, **opts):
        root = Path(settings.BASE_DIR) / "data" / "fw_labels"
        manifests = list(root.glob(f"*/{plan}/manifest.json"))
        if not manifests:
            raise CommandError(f"没有 {plan} 的货唛清单,先跑 pipeline_labels --plan {plan}")
        items = []
        for m in manifests:
            items.extend(json.loads(m.read_text(encoding="utf-8")))
        items = [x for x in items if Path(x.get("file", "")).exists()]
        if not items:
            raise CommandError("清单里的 PDF 都不在了,重跑 pipeline_labels")

        body = feishu.build_text(plan, items)
        if to:
            target, target_type = to, to_type
        elif chat_id:
            target, target_type = chat_id, "chat_id"
        else:
            target = os.environ.get("FEISHU_RECEIVE_ID") or os.environ.get("FEISHU_CHAT_ID", "")
            target_type = (os.environ.get("FEISHU_RECEIVE_ID_TYPE")
                           or ("chat_id" if os.environ.get("FEISHU_CHAT_ID") else to_type))
        if dry_run:
            self.stdout.write(body)
            self.stdout.write(f"  发送目标: {target_type}:{target or '-'}")
            for x in items:
                self.stdout.write(f"  文件: {x['file']}")
            return
        if not target:
            raise CommandError("缺接收人: 给 --to/--chat-id,或配 FEISHU_RECEIVE_ID")
        try:
            feishu.text(target, body, target_type)
            for x in items:
                feishu.file_message(target, Path(x["file"]), target_type)
        except RuntimeError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(
            f"已发飞书: {len(items)} 票货唛 + FBA 清单 → {target_type}:{target}"))
