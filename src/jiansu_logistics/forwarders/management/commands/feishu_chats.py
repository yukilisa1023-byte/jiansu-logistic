from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import feishu


class Command(BaseCommand):
    help = "列出飞书机器人所在群(拿 chat_id);需 im:chat:readonly"

    def handle(self, *args, **opts):
        try:
            rows = feishu.list_chats()
        except RuntimeError as e:
            raise CommandError(str(e))
        if not rows:
            self.stdout.write("机器人还没被拉进任何群")
            return
        for row in rows:
            self.stdout.write(f"{row.get('chat_id')}\t{row.get('name') or '-'}")
