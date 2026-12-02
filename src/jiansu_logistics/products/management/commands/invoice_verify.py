"""人工核验发票:核对完成后打标记,清 .UNVERIFIED,写 .verify.json。

生成 ≠ 可下单。invoice_build/form_build 产出的发票都带 .UNVERIFIED;
核验本命令记录 核对人 + sha256,文件被改过(sha 不符)拒绝。
"""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Command(BaseCommand):
    help = "人工核验发票:--file <发票> --by <核对人>"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True)
        parser.add_argument("--by", required=True, help="核对人")
        parser.add_argument("--note", default="")

    def handle(self, *args, file: str, by: str, note: str, **opts):
        path = Path(file)
        if not path.exists():
            raise CommandError(f"文件不存在: {path}")
        marker = Path(str(path) + ".UNVERIFIED")
        sha = _sha(path)
        if marker.exists():
            try:
                info = json.loads(marker.read_text(encoding="utf-8"))
            except ValueError:
                info = {}
            gen_sha = info.get("sha256")
            if gen_sha and gen_sha != sha:
                raise CommandError(
                    "文件在生成后被改动过(sha256 不一致):重新生成并重新核验,"
                    "或用 --file 指向正确版本")
        else:
            self.stdout.write(self.style.WARNING(
                "没有 .UNVERIFIED 标记(旧文件/已核过):按当前文件内容记录核验"))
        verify = Path(str(path) + ".verify.json")
        verify.write_text(json.dumps({
            "file": str(path), "sha256": sha, "verified_by": by,
            "verified_at": datetime.now().isoformat(timespec="seconds"),
            "note": note}, ensure_ascii=False, indent=1), encoding="utf-8")
        if marker.exists():
            marker.unlink()
        self.stdout.write(self.style.SUCCESS(
            f"已核验: {path.name} by {by};可以进入下单(fw_import)"))
