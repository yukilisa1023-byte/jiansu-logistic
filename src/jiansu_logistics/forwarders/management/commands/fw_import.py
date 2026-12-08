from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import portal
from jiansu_logistics.forwarders.sites import DEFAULT_SITE, FORWARDERS


class Command(BaseCommand):
    help = "货代表单导入 = 下单(不可逆)。必须 --confirm <文件里的 FBA 单号原样输一遍>"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE, choices=list(FORWARDERS))
        parser.add_argument("--file", required=True, help="填好的货代表单(xls/xlsx)")
        parser.add_argument("--confirm", default="",
                            help="确认闸:文件只有一个 FBA 就输它;多个 FBA 用逗号原样列全")

    def handle(self, *args, site: str, file: str, confirm: str, **opts):
        from pathlib import Path
        p = Path(file)
        if p.suffix.lower() not in (".xls", ".xlsx"):
            raise CommandError(f"只接受 .xls/.xlsx 表单: {file}")
        if not p.exists():
            raise CommandError(f"文件不存在: {file}")
        if Path(str(file) + ".UNVERIFIED").exists():
            raise CommandError("发票还没人工核验:先核对后跑 invoice_verify --file "
                               f"\"{file}\" --by <核对人>,再下单")
        try:
            order_no = portal.order_no_in_file(file)
            all_fbas = portal.fbas_in_file(file)
        except Exception as e:   # 坏文件/读失败一律拒,别吐 traceback 也别当空
            raise CommandError(f"读表单失败,拒绝下单: {e.__class__.__name__}: {e}")
        self.stdout.write(f"即将上传并下单: {file}")
        if not order_no:
            self.stdout.write(self.style.WARNING(
                "   文件里没抓到 FBA 单号 —— 确认闸无法通过,拒执行"))
            raise CommandError(
                "抓不到客户单号,拒绝下单;检查客户单号是否在前 100 行×50 列,"
                "公式请用 Excel/WPS 另存一次让缓存值落盘")
        all_fbas = all_fbas or [order_no]
        if order_no not in all_fbas:
            all_fbas.append(order_no)
        required = ",".join(all_fbas) if len(all_fbas) > 1 else order_no
        self.stdout.write(f"   文件里的客户单号: {', '.join(all_fbas)}")
        if len(all_fbas) > 1:
            self.stdout.write(self.style.WARNING(
                f"文件含 {len(all_fbas)} 个 FBA;确认闸与查重都覆盖全部"))
        # 确认闸先过,避免拼错 FBA 还去打一遍平台接口
        if confirm != required:
            raise CommandError(f"确认闸不匹配:把文件里的 FBA 原样传入 --confirm {required}")
        try:
            for fba_one in all_fbas:
                existing = portal.find_by_fba(site, fba_one)
                if existing:
                    sns = ", ".join(r["运单号"] for r in existing)
                    raise CommandError(f"{site} 平台已有 {fba_one}: {sns} —— 别重复下单,先核对")
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n先跑: fw_login --site {site}")
        except RuntimeError as e:
            raise CommandError(f"查重失败,拒绝下单: {e}")

        env = portal.upload_form(site, file)
        ok = str(env.get("success")) in ("1", "True")
        self.stdout.write(f"结果: {env.get('info') or '无消息'}")
        for e in env.get("errors") or []:
            self.stdout.write(self.style.ERROR(f"   [{e.get('attribute', '')}] {e.get('errorInfo', '')}"))
        if not ok:
            raise CommandError("下单失败(平台未接受)")
        self.stdout.write(self.style.SUCCESS(f"已下单: {order_no}。要撤: fw_cancel --site {site} --sn <运单号>"))
        self.stdout.write(f"先真实查单确认: fw_query --site {site} --fba {order_no}"
                          "(查不到 = 可能没下成功,停,别继续贴标)")
        self.stdout.write("下一步: 下载物流发票并发打包群 → pipeline_labels --plan <批次号> "
                          "→ feishu_send_labels --plan <批次号>;次日追踪 pipeline_track --plan <批次号>")
