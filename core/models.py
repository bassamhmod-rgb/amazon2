from django.db import models
from django.core.validators import RegexValidator

ABOUT_DEFAULT = 'مع أمازون سوريا ستحصل على متجرك الإلكتروني الخاص مع لوحة تحكم لتخصيص و متابعة كل تفاصيل موقعك مع إدارة كاملة لكل العمليات المحاسبية فهو سيعمل معك كبرنامج محاسبة متكامل لا تتردد بالتواصل معنا'
TERMS_DEFAULT = 'كل ما يتعلق بعمليات الدفع يتم تنظيمها و إضافتها من قبل التاجر و هي مسؤوليته الخاصة\nكل ما يتعلق بعمليات توصيل الطلبات و ما يترتب عليها هي مسؤولية التاجر'


class PlatformSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    about_text = models.TextField("حول المنصة", blank=True, default=ABOUT_DEFAULT)
    terms_text = models.TextField("الشروط والأحكام", blank=True, default=TERMS_DEFAULT)
    whatsapp_number = models.CharField(
        "رقم واتساب", max_length=15, blank=True, default="963966836134",
        validators=[RegexValidator(r"^[1-9][0-9]{6,14}$", "أدخل الرقم الدولي بالأرقام فقط دون + أو مسافات.")],
        help_text="الرقم الدولي دون + أو مسافات، مثال: 963966836134",
    )
    contact_email = models.EmailField("البريد الإلكتروني", blank=True, default="amazon.syria.2026@gmail.com")

    class Meta:
        verbose_name = "إعدادات صفحات المنصة"
        verbose_name_plural = "إعدادات صفحات المنصة"
        constraints = [models.CheckConstraint(check=models.Q(id=1), name="platform_settings_singleton")]

    def __str__(self):
        return "إعدادات صفحات المنصة"

    @classmethod
    def load(cls):
        return cls.objects.filter(pk=1).first() or cls()
