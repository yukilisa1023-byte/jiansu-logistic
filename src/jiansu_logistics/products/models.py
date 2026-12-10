from django.db import models


class Listing(models.Model):
    """msku ↔ fnsku ↔ sku 映射。来源:发货计划明细(领星 listing 接口 403,不碰)。
    sku 为空 = 还没认领(进 Unclaimed 提示)。"""

    msku = models.CharField("MSKU", max_length=128)
    sid = models.BigIntegerField("店铺sid", null=True, blank=True)
    fnsku = models.CharField("FNSKU", max_length=32, blank=True, default="")
    asin = models.CharField("ASIN", max_length=16, blank=True, default="")
    parent_asin = models.CharField("父ASIN", max_length=16, blank=True, default="")
    sku = models.CharField("本地SKU", max_length=64, blank=True, default="", db_index=True)
    shop_name = models.CharField("店铺", max_length=128, blank=True, default="")

    class Meta:
        verbose_name = "MSKU映射"
        verbose_name_plural = "MSKU映射"
        constraints = [
            models.UniqueConstraint(fields=["msku", "sid"], name="uniq_listing_msku_sid"),
        ]

    def __str__(self) -> str:
        return f"{self.msku} -> {self.sku or '(未认领)'}"


class Customs(models.Model):
    """报关行:(SKU × 货代 × 国家)。同一 SKU 不同国家 HS/单价本来就不同,别当冲突。
    src 优先级 领星1 > 历史真表单2 > 手填3 > 模板4(小的赢)。sku 空串=未挂(SQLite UNIQUE 里 NULL 会废去重)。"""

    SRC_CHOICES = [("lingxing", "领星"), ("form", "历史真表单"),
                   ("manual", "手填"), ("template", "模板首行")]

    sku = models.CharField("SKU", max_length=64, blank=True, default="", db_index=True)
    provider = models.CharField("货代", max_length=64, blank=True, default="")
    country = models.CharField("国家", max_length=32, blank=True, default="")
    name_cn = models.CharField("中文品名", max_length=256, blank=True, default="")
    hs_code = models.CharField("HS编码", max_length=32, blank=True, default="")
    material = models.CharField("材质", max_length=128, blank=True, default="")
    usage = models.CharField("用途", max_length=128, blank=True, default="")
    brand = models.CharField("品牌", max_length=128, blank=True, default="")
    model = models.CharField("型号", max_length=128, blank=True, default="")
    price = models.DecimalField("申报单价", max_digits=12, decimal_places=4, null=True, blank=True)
    currency = models.CharField("币种", max_length=8, blank=True, default="")
    link = models.CharField("链接", max_length=512, blank=True, default="")
    src = models.CharField("来源", max_length=16, choices=SRC_CHOICES, default="template")
    src_file = models.CharField("来源文件", max_length=512, blank=True, default="")
    checked = models.CharField("核验", max_length=16, blank=True, default="",
                               help_text="空=未核;suspect=可疑;accepted/rejected 见 Verdict")
    raw_json = models.JSONField("原始行", default=dict, blank=True)
    # 无 FBA 的多产品文件按行拆分:未挂行各占一条,line_key=L001…;已挂行留空
    line_key = models.CharField("源表行标识", max_length=32, blank=True, default="")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "报关行"
        verbose_name_plural = "报关行"
        constraints = [
            models.UniqueConstraint(fields=["src_file", "sku", "provider", "country", "line_key"],
                                    name="uniq_customs_row"),
        ]

    def __str__(self) -> str:
        return f"{self.sku or '(未挂)'} {self.provider} {self.country} {self.hs_code}"


class ShopTax(models.Model):
    """发货店铺的税号档案:店铺 × 国家 → VAT/EORI(自税递延按店铺绑定)。
    sid 优先;老数据只有店铺名时用 shop_name 兜底。"""

    sid = models.BigIntegerField("店铺sid", null=True, blank=True)
    shop_name = models.CharField("店铺名", max_length=128, blank=True, default="")
    country = models.CharField("国家", max_length=8)
    vat = models.CharField("VAT号", max_length=64, blank=True, default="")
    eori = models.CharField("EORI号", max_length=64, blank=True, default="")
    reg_company = models.CharField("注册公司", max_length=256, blank=True, default="")
    reg_addr = models.CharField("注册地址", max_length=512, blank=True, default="")
    shop_link = models.CharField("店铺链接", max_length=512, blank=True, default="")
    note = models.CharField("备注", max_length=256, blank=True, default="")
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "店铺税号"
        verbose_name_plural = "店铺税号"
        constraints = [
            models.UniqueConstraint(fields=["sid", "country"], name="uniq_shoptax_sid_country"),
            models.UniqueConstraint(fields=["shop_name", "country"],
                                    name="uniq_shoptax_name_country",
                                    condition=~models.Q(shop_name="")),
        ]

    def __str__(self) -> str:
        return f"{self.shop_name or self.sid}/{self.country} {self.vat}"


class Aux(models.Model):
    """辅料与用量(发货单 aux_list 的数据源)。"""

    sku = models.CharField("SKU", max_length=64)
    aux_sku = models.CharField("辅料SKU", max_length=64)
    aux_name = models.CharField("辅料名", max_length=256, blank=True, default="")
    qty = models.DecimalField("用量", max_digits=12, decimal_places=2, default=0)
    # 领星关联口径:每 sku_qty 件商品用 qty 个辅料(如外箱 205 件/个)
    sku_qty = models.IntegerField("商品数量基数", default=1)

    class Meta:
        verbose_name = "辅料"
        verbose_name_plural = "辅料"
        constraints = [
            models.UniqueConstraint(fields=["sku", "aux_sku"], name="uniq_aux_sku"),
        ]

    def __str__(self) -> str:
        return f"{self.sku} + {self.aux_sku} ×{self.qty}"


class Unclaimed(models.Model):
    """认不出来的行,等人工指认。绝不猜。"""

    key = models.CharField("标识", max_length=256, unique=True)
    msku = models.CharField("MSKU/对象", max_length=128, blank=True, default="")
    reason = models.CharField("原因", max_length=256, blank=True, default="")
    detail = models.CharField("详情", max_length=512, blank=True, default="")
    seen_in = models.CharField("出处", max_length=256, blank=True, default="")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "待认领"
        verbose_name_plural = "待认领"

    def __str__(self) -> str:
        return f"{self.key}: {self.reason}"


class Verdict(models.Model):
    """人工判定。同时镜像 data/customs_verdicts.json —— 库可重建,判定不能丢。"""

    src_file = models.CharField("来源文件", max_length=512)
    sku = models.CharField("SKU", max_length=64, blank=True, default="")
    line_key = models.CharField("源表行标识", max_length=32, blank=True, default="")
    verdict = models.CharField("判定", max_length=8,
                               choices=[("accept", "对"), ("reject", "错")])
    reason = models.CharField("原因", max_length=256, blank=True, default="")
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        verbose_name = "判定"
        verbose_name_plural = "判定"
        constraints = [
            models.UniqueConstraint(fields=["src_file", "sku", "line_key"],
                                    name="uniq_verdict"),
        ]

    def __str__(self) -> str:
        return f"{self.src_file} {self.sku} {self.verdict}"
