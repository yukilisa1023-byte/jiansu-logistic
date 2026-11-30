from django.db import models


class Carrier(models.Model):
    name = models.CharField("名称", max_length=64, unique=True)
    contact = models.CharField("联系方式", max_length=128, blank=True, default="")
    notes = models.TextField("备注", blank=True, default="")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "物流商"
        verbose_name_plural = "物流商"

    def __str__(self) -> str:
        return self.name
