from django.db import models

from jiansu_logistics.carriers.models import Carrier


class QuoteSource(models.Model):
    """报价出处:Excel 文件、微信 bot 消息、手工录入。"""

    KIND_CHOICES = [
        ("bot", "微信 bot"),
        ("excel", "Excel 导入"),
        ("manual", "手工录入"),
    ]

    kind = models.CharField("来源类型", max_length=8, choices=KIND_CHOICES)
    ref = models.CharField("出处", max_length=512, blank=True, default="", help_text="文件路径或消息 id")
    sha256 = models.CharField("文件指纹", max_length=64, blank=True, default="", help_text="防重复导入")
    note = models.TextField("备注", blank=True, default="")
    synced_path = models.CharField("同步到源表", max_length=512, blank=True, default="",
                                   help_text="上传/ bot 文件回写到货代源表目录的路径")
    captured_at = models.DateTimeField("采集时间", auto_now_add=True)

    class Meta:
        verbose_name = "报价来源"
        verbose_name_plural = "报价来源"

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.ref}".strip()


class Quote(models.Model):
    """一条 = 一个物流商渠道的一个价格段。"""

    MODE_CHOICES = [
        ("air", "空运"),
        ("sea", "海运"),
        ("rail", "铁路"),
        ("truck", "卡航"),
        ("express", "快递"),
        ("other", "其他"),
    ]

    carrier = models.ForeignKey(Carrier, on_delete=models.PROTECT, verbose_name="物流商")
    product = models.CharField("产品/品类", max_length=128, blank=True, default="",
                               help_text="经济性表按产品分 sheet 时有值")
    channel = models.CharField("渠道(领星命名)", max_length=128, blank=True, default="")
    channel_original = models.CharField("货代原渠道名", max_length=255, blank=True, default="")
    mode = models.CharField("运输方式", max_length=8, choices=MODE_CHOICES, default="air")
    origin = models.CharField("起运地", max_length=64, blank=True, default="")
    destination = models.CharField("目的地/仓", max_length=128, blank=True, default="")
    country = models.CharField("国家", max_length=32, blank=True, default="")
    weight_min = models.DecimalField("重量下限kg", max_digits=10, decimal_places=2, null=True, blank=True)
    weight_max = models.DecimalField("重量上限kg", max_digits=10, decimal_places=2, null=True, blank=True)
    price = models.DecimalField("单价", max_digits=12, decimal_places=4, null=True, blank=True)
    currency = models.CharField("币种", max_length=8, default="CNY")
    min_charge = models.DecimalField("最低消费", max_digits=12, decimal_places=2, null=True, blank=True)
    surcharge = models.CharField("附加费规则", max_length=256, blank=True, default="", help_text="如:眼镜+2/kg")
    transit_min = models.PositiveSmallIntegerField("时效下限天", null=True, blank=True)
    transit_max = models.PositiveSmallIntegerField("时效上限天", null=True, blank=True)
    valid_from = models.DateField("有效期起", null=True, blank=True)
    valid_to = models.DateField("有效期止", null=True, blank=True)
    source = models.ForeignKey(
        QuoteSource, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="来源"
    )
    raw_json = models.JSONField("原始行", default=dict, blank=True, help_text="Excel 原始全列,兜底不丢信息")
    created_at = models.DateTimeField("录入时间", auto_now_add=True)

    class Meta:
        verbose_name = "报价"
        verbose_name_plural = "报价"
        indexes = [
            models.Index(fields=["country", "destination"]),
            models.Index(fields=["valid_to"]),
        ]

    def __str__(self) -> str:
        span = ""
        if self.weight_min is not None or self.weight_max is not None:
            span = f" {self.weight_min}-{self.weight_max}kg"
        return f"{self.carrier} {self.channel}{span} {self.price}{self.currency}"



