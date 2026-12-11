from django.test import SimpleTestCase

from jiansu_logistics.products.english import material_en, to_en


class EnglishTermsTest(SimpleTestCase):
    def test_names(self) -> None:
        self.assertEqual(to_en("滑雪眼镜"), "Ski goggles")
        self.assertEqual(to_en("滑雪眼镜镜片"), "Ski goggle lens")
        self.assertEqual(to_en("护膝VINE-肌肉贴6卷"), "Knee supportVINE-Muscle tape6卷")
        self.assertEqual(to_en("自行车坐垫"), "Bicycle saddle")
        self.assertEqual(to_en("完全不认识的词"), "")

    def test_material(self) -> None:
        self.assertEqual(material_en("PU、Plastic、Foam"), "PU、Plastic、Foam")
        self.assertEqual(material_en("羊毛,聚酯纤维"), "Wool、Polyester")
