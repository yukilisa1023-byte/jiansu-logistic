from django.db import models


class Carrier(models.Model):
    name = models.CharField("名称", max_length=64, unique=True)
    aliases = models.CharField("别名", max_length=256, blank=True, default="",
                               help_text="逗号分隔(如 领星/报价表里的不同叫法)")
    contact = models.CharField("联系方式", max_length=128, blank=True, default="")
    op_fee = models.DecimalField("单票操作费", max_digits=10, decimal_places=2,
                                 null=True, blank=True,
                                 help_text="元/票;比价表展示用,来源货代报价/时效工作簿")
    notes = models.TextField("备注", blank=True, default="")
    manual_score = models.PositiveSmallIntegerField(
        "人工评分", null=True, blank=True,
        help_text="0-100;用于补录系统不知道的丢件/服务问题。最终分=min(自动分,人工分),不能抬高")
    manual_note = models.CharField("人工评分说明", max_length=256, blank=True, default="")
    manual_updated_at = models.DateTimeField("人工评分时间", null=True, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "物流商"
        verbose_name_plural = "物流商"

    def __str__(self) -> str:
        return self.name


class CarrierIncident(models.Model):
    """物流商事故记录(丢货/破损/延误/理赔)。物流信任档案的数据源。"""

    KIND_CHOICES = [("lost", "丢货"), ("damaged", "破损"),
                    ("delayed", "延误"), ("other", "其他")]
    CLAIM_CHOICES = [("none", "未报"), ("filed", "已报"),
                     ("paid", "已赔"), ("rejected", "拒赔")]

    carrier = models.ForeignKey(Carrier, on_delete=models.CASCADE,
                                related_name="incidents", verbose_name="物流商")
    kind = models.CharField("类型", max_length=8, choices=KIND_CHOICES, default="lost")
    occurred_on = models.DateField("发生日期")
    reference = models.CharField("运单/FBA/计划号", max_length=128, blank=True, default="")
    shipment_sn = models.CharField("发货单号(快照)", max_length=32, blank=True, default="",
                                   help_text="发货单 7 天缓存清掉后仍可追溯")
    shipment = models.ForeignKey("lingxing.Shipment", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="incidents",
                                 verbose_name="关联发货单")
    sku = models.CharField("SKU", max_length=64, blank=True, default="")
    qty = models.PositiveIntegerField("件数", default=0)
    amount = models.DecimalField("货值", max_digits=12, decimal_places=2, null=True, blank=True)
    claim_amount = models.DecimalField("理赔金额", max_digits=12, decimal_places=2, null=True, blank=True)
    claim_status = models.CharField("理赔状态", max_length=8, choices=CLAIM_CHOICES, default="none")
    description = models.TextField("经过", blank=True, default="")
    created_at = models.DateTimeField("记录时间", auto_now_add=True)

    class Meta:
        verbose_name = "物流商事故"
        verbose_name_plural = "物流商事故"
        indexes = [models.Index(fields=["carrier", "kind"])]

    def __str__(self) -> str:
        return f"{self.carrier} {self.get_kind_display()} {self.occurred_on}"
