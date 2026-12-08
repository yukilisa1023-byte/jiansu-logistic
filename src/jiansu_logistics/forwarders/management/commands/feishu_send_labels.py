import hashlib
import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import feishu

LABEL_ROOT = Path(settings.BASE_DIR) / "data" / "fw_labels"
SENT_DIR = Path(settings.BASE_DIR) / "data" / "feishu_sent"


def file_sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Command(BaseCommand):
    help = "把 FBA 号 + 下载好的物流发票 PDF 发到飞书群(阿姨打包贴标)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--chat-id", default="", help="飞书群 chat_id,默认 FEISHU_CHAT_ID")
        parser.add_argument("--to", default="", help="单聊接收人 open_id/user_id/email")
        parser.add_argument("--to-type", default="open_id",
                            choices=["open_id", "user_id", "email", "chat_id"])
        parser.add_argument("--dry-run", action="store_true", help="只打印,不发")

    def handle(self, *args, plan: str, chat_id: str, to: str, to_type: str,
               dry_run: bool, **opts):
        manifests = list(LABEL_ROOT.glob(f"*/{plan}/manifest.json"))
        if not manifests:
            raise CommandError(f"没有 {plan} 的物流发票清单,先跑 pipeline_labels --plan {plan}")
        items = []
        for m in manifests:
            items.extend(json.loads(m.read_text(encoding="utf-8")))
        items = [x for x in items if Path(x.get("file", "")).exists()]
        if not items:
            raise CommandError("清单里的 PDF 都不在了,重跑 pipeline_labels")
        # 发送顺序:先 FBA标签(data/labels),再物流发票(fw_labels)
        items.sort(key=lambda x: 1 if "/fw_labels/" in Path(
            x.get("file", "")).as_posix() else 0)
        # 只发两类:FBA FBA标签 + 货代物流发票;发票/表单/其它文件一律拒发
        bad = []
        for x in items:
            p = Path(x.get("file", "")).resolve()
            if p.suffix.lower() != ".pdf" or not any(part in ("fw_labels", "labels")
                                                     for part in p.parts):
                bad.append(str(p))
        if bad:
            raise CommandError("清单含非FBA标签/物流发票文件,拒发(打包群只发两类 PDF):\n  "
                               + "\n  ".join(bad[:10]))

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

        # 去重台账:按「目标 + 内容 sha256」记,重跑只补没发成功的,不重复刷屏
        target_key = f"{target_type}:{target}"
        done = self._done_hashes(plan, target_key)
        text_hash = "text:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
        if text_hash not in done:
            try:
                feishu.text(target, body, target_type)
            except RuntimeError as e:
                raise CommandError(f"文本发送失败,整批未发: {e}")
            self._mark(plan, target_key, text_hash)
            done.add(text_hash)

        sent, skipped, failed = 0, 0, []
        for x in items:
            p = Path(x["file"])
            digest = file_sha(p)
            if digest in done:
                skipped += 1
                continue
            try:
                feishu.file_message(target, p, target_type)
            except RuntimeError as e:  # 单个失败不中断,最后汇总
                failed.append(f"{p.name}: {e}")
                continue
            self._mark(plan, target_key, digest)
            done.add(digest)
            sent += 1
        if failed:
            raise CommandError(
                f"已发 {sent} 个,跳过已发 {skipped} 个,失败 {len(failed)} 个"
                "(重跑只会补失败/新增文件):\n  " + "\n  ".join(failed[:10]))
        if sent == 0 and skipped:
            self.stdout.write(self.style.WARNING(
                f"全部 {skipped} 个文件此前已发过,跳过 → {target_type}:{target}"))
            return
        self.stdout.write(self.style.SUCCESS(
            f"已发飞书: {sent} 个 PDF(跳过已发 {skipped})→ {target_type}:{target}"))

    def _ledger_path(self, plan: str) -> Path:
        return SENT_DIR / f"{plan}.json"

    def _done_hashes(self, plan: str, target_key: str) -> set[str]:
        p = self._ledger_path(plan)
        try:
            blob = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return set((blob.get("targets") or {}).get(target_key) or [])

    def _mark(self, plan: str, target_key: str, digest: str) -> None:
        """每成功一个立刻原子落账:进程中断后重跑不会重发。"""
        p = self._ledger_path(plan)
        try:
            blob = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            blob = {}
        targets = blob.setdefault("targets", {})
        targets.setdefault(target_key, [])
        if digest not in targets[target_key]:
            targets[target_key].append(digest)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
